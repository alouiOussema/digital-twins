/** Points on a circle of `radius` metres around (lat, lon), to draw a zone on the map. */
export function circle(lat: number, lon: number, radius: number) {
  const lats: number[] = [];
  const lons: number[] = [];
  for (let k = 0; k <= 48; k++) {
    const a = (2 * Math.PI * k) / 48;
    lats.push(lat + (radius * Math.sin(a)) / 111320);
    lons.push(lon + (radius * Math.cos(a)) / (111320 * Math.cos((lat * Math.PI) / 180)));
  }
  return { lats, lons };
}
