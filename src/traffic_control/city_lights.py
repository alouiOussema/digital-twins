"""How the traffic lights run during a scenario (S1, S2, S3...).

    fixed   every light keeps the plan of the map (today, and the official runs)
    ai      the trained AI agent runs the busiest junction (traffic_lights.junction);
            the 18 other lights keep their fixed plans, as in training
    mixed   the AI agent runs the busiest junction, and the 18 other lights are
            sensor-based (actuated), what a modernised city could have

Used by src/scenarios/run_scenarios.py --lights <mode>. The AI is the version
named by traffic_lights.model in config.yaml (generated/traffic_lights/runs/).
"""

import itertools
from pathlib import Path

from src.traffic_control.environment import Controller, read_layout, sumolib, traci

LIGHT_MODES = ["fixed", "ai", "mixed"]
_labels = itertools.count()


def actuated_programs(net_file: Path, tls_ids: list[str], out_file: Path) -> Path:
    """The map's own phases of each light, as sensor-based programs: a green lasts
    5 to 45 s while cars keep arriving. Loaded last, so they replace the fixed plans."""
    net = sumolib.net.readNet(str(net_file), withPrograms=True)
    logics = []
    for tls_id in tls_ids:
        program = next(iter(net.getTLS(tls_id).getPrograms().values()))
        phases = []
        for p in program.getPhases():
            if "y" in p.state.lower() or not any(c in "Gg" for c in p.state):
                phases.append(f'        <phase duration="{p.duration:g}" state="{p.state}"/>')
            else:
                phases.append(f'        <phase duration="12" minDur="5" maxDur="45" state="{p.state}"/>')
        logics.append(
            f'    <tlLogic id="{tls_id}" type="actuated" programID="actuated" offset="0">\n'
            '        <param key="detector-gap" value="2.0"/>\n' + "\n".join(phases) +
            '\n    </tlLogic>')
    out_file.write_text("<additional>\n" + "\n".join(logics) + "\n</additional>\n",
                        encoding="utf-8")
    return out_file


class LightRunner:
    """Runs one SUMO command with the lights of `mode` (see run_sumo's runner)."""

    def __init__(self, mode: str, config: dict, attacked: bool = False, defended: bool = False,
                 seed: int = 0):
        """attacked: the light's sensors are falsified (S4, security.light_sensors).
        defended: they are cross-checked with a camera count; on disagreement the
        light runs its fixed plan (safe mode) until they agree again."""
        from stable_baselines3 import DQN

        from src.traffic_control.train_lights import net_file, run_dir, run_settings

        assert mode in ("ai", "mixed"), mode
        self.mode, self.config = mode, config
        self.attacked, self.defended, self.seed = attacked, defended, seed
        self.alerts: list[dict] = []
        self.indicators: dict = {}
        self.net_file = net_file(config)
        lights = config["traffic_lights"]
        self.version = lights["model"]
        self.settings = run_settings(config, self.version)
        self.layout = read_layout(self.net_file, lights["junction"])
        self.model = DQN.load(run_dir(config, self.version) / "model.zip")
        self.others = [t.getID() for t in sumolib.net.readNet(str(self.net_file)).getTrafficLights()
                       if t.getID() != self.layout.tls_id]

    def __call__(self, cmd: list[str], out_dir: Path, duration_s: int, log) -> None:
        cmd = list(cmd)
        if self.mode == "mixed":
            add = cmd.index("--additional-files") + 1
            cmd[add] += "," + str(actuated_programs(self.net_file, self.others,
                                                    out_dir / "actuated_lights.xml"))
        label = f"scenario_lights{next(_labels)}"
        traci.start(cmd, label=label, stdout=log)
        conn = traci.getConnection(label)
        try:
            self._run(conn, duration_s)
        finally:
            conn.close()

    def _run(self, conn, duration_s: int) -> None:
        from src.security.attacks import LightSensorAttack
        from src.security.detection import SensorCrossCheck

        s, tls = self.settings, self.layout.tls_id
        security = self.config.get("security", {})
        fixed_program = conn.trafficlight.getProgram(tls)
        control = Controller(conn, self.layout, s["min_green_s"], s["yellow_s"], s["watch_exits"])
        attack = LightSensorAttack(self.layout, security) if self.attacked else None
        check = (SensorCrossCheck(self.layout, security["detection"], self.seed)
                 if self.defended else None)
        safe_since, safe_total, false_alarms, first_alert = None, 0.0, 0, None
        control.apply(0, s["decision_every_s"])
        while conn.simulation.getTime() < duration_s:
            now = conn.simulation.getTime()
            true = control.observe()
            seen = attack(true, now) if attack else true
            change = check.step(seen, true) if check else None
            if change == "enter":
                conn.trafficlight.setProgram(tls, fixed_program)
                safe_since = now
                under_attack = bool(attack and attack.active(now))
                first_alert = first_alert if first_alert is not None or not under_attack else now
                false_alarms += 0 if under_attack else 1
                lat, lon = self._junction_point()
                self.alerts.append({
                    "t_s": float(now), "detector": "light_sensors", "target": tls, "lat": lat, "lon": lon,
                    "attack_id": "light_sensors" if under_attack else None,
                    "message": "AI light: its sensors disagree with the camera count, "
                               "back to the fixed plan (safe mode)"})
            elif change == "leave":
                safe_total += now - safe_since
                safe_since = None
                self._resume(conn, control)
            if check and check.safe_mode:
                conn.simulationStep(float(now + s["decision_every_s"]))
            else:
                action, _ = self.model.predict(seen, deterministic=True)
                control.apply(int(action), now + s["decision_every_s"])
        if safe_since is not None:
            safe_total += conn.simulation.getTime() - safe_since
        if self.defended:
            start = security.get("light_sensors", {}).get("start_s")
            self.indicators = {
                "light_detection_delay_s": (first_alert - start) if (self.attacked and first_alert is not None) else None,
                "light_safe_mode_s": safe_total,
                "light_false_alarms": false_alarms,
            }

    def _resume(self, conn, control) -> None:
        """Hand the junction back to the AI, through an amber if needed."""
        from src.traffic_control.environment import amber

        tls, greens = self.layout.tls_id, self.layout.greens
        current = conn.trafficlight.getRedYellowGreenState(tls)
        g = greens.index(current) if current in greens else 0
        if current != greens[g]:
            conn.trafficlight.setRedYellowGreenState(tls, amber(current, greens[g]))
            conn.simulationStep(float(conn.simulation.getTime() + control.yellow_s))
        conn.trafficlight.setRedYellowGreenState(tls, greens[g])
        control.green, control.green_since = g, conn.simulation.getTime()

    def _junction_point(self) -> tuple[float, float]:
        if not hasattr(self, "_point"):
            net = sumolib.net.readNet(str(self.net_file))
            edge = net.getLane(self.layout.entering[0]).getEdge()
            lon, lat = net.convertXY2LonLat(*edge.getToNode().getCoord())
            self._point = (lat, lon)
        return self._point
