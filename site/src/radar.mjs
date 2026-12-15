// Halftone radar drawings for the site, in the same language as the app's RadarScope:
// dots on rings that shrink and fade behind a sweep line, with vermilion echoes for change.

const TAU = Math.PI * 2;
const round = (value) => Math.round(value * 100) / 100;

function behind(sweep, angle) {
  let delta = (sweep - angle) % TAU;
  if (delta < 0) delta += TAU;
  return delta;
}

/**
 * A radar scope as an SVG string.
 * @param {object} o
 * @param {number} [o.rings] ring count
 * @param {number} [o.step] distance between rings
 * @param {number} [o.density] dots per unit of radius
 * @param {number} [o.sweepDeg] sweep angle in degrees (0 = east, negative = up)
 * @param {number} [o.fade] share of the circle over which dots fade behind the sweep
 * @param {[number, number]} [o.r] smallest dot radius and growth
 * @param {[number, number]} [o.o] lowest opacity and growth
 * @param {boolean} [o.beam] draw the sweep line
 * @param {{ring: number, deg: number}[]} [o.echoes] changed items
 * @param {string} [o.className]
 */
export function scope({
  rings = 5,
  step = 18,
  density = 0.62,
  sweepDeg = -40,
  fade = 1.4,
  r = [0.7, 2.6],
  o = [0.22, 0.78],
  beam = true,
  echoes = [],
  className = "",
  standalone = false,
} = {}) {
  const sweep = (sweepDeg * Math.PI) / 180;
  const parts = [];
  for (let ring = 1; ring <= rings; ring += 1) {
    const radius = ring * step;
    const count = Math.max(6, Math.round(radius * density));
    for (let k = 0; k < count; k += 1) {
      const angle = (k / count) * TAU - Math.PI;
      const f = Math.max(0, 1 - behind(sweep, angle) / (Math.PI * fade));
      parts.push(
        `<circle cx="${round(radius * Math.cos(angle))}" cy="${round(radius * Math.sin(angle))}" r="${round(r[0] + f * r[1])}" opacity="${round(o[0] + f * o[1])}"/>`,
      );
    }
  }
  const outer = rings * step;
  const beamEnd = outer * 1.04;
  const beamLine = beam
    ? `<line class="scope-beam"${standalone ? ' stroke="#000" stroke-width="1.4" opacity=".7"' : ""} x1="0" y1="0" x2="${round(beamEnd * Math.cos(sweep))}" y2="${round(beamEnd * Math.sin(sweep))}"/>`
    : "";
  const echoMarks = echoes
    .map(({ ring, deg }) => {
      const a = (deg * Math.PI) / 180;
      const x = round(ring * step * Math.cos(a));
      const y = round(ring * step * Math.sin(a));
      return `<g class="scope-echo"><circle class="scope-echo-halo" cx="${x}" cy="${y}" r="${round(step * 0.5)}"/><circle class="scope-echo-core" cx="${x}" cy="${y}" r="${round(step * 0.26)}"/></g>`;
    })
    .join("");
  const box = outer + step * 0.7;
  const head = standalone
    ? `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${-box} ${-box} ${box * 2} ${box * 2}">`
    : `<svg class="scope ${className}" viewBox="${-box} ${-box} ${box * 2} ${box * 2}" aria-hidden="true" focusable="false">`;
  return `${head}<g class="scope-dots">${parts.join("")}${beamLine}</g>${echoMarks}<circle class="scope-centre" cx="0" cy="0" r="${round(step * 0.22)}"/></svg>`;
}

/** "Learn": the agent reading a page, drawn as halftone text lines being scanned. */
export function readingGlyph() {
  const rows = [
    [11, 1],
    [8, 0.55],
    [10, 0.55],
    [6, 0.3],
    [9, 0.18],
  ];
  const dots = [];
  rows.forEach(([len, strength], row) => {
    for (let i = 0; i < len; i += 1) {
      const fadeAlong = 1 - i / (len + 4);
      const s = strength * fadeAlong;
      dots.push(
        `<circle cx="${8 + i * 9}" cy="${10 + row * 11}" r="${round(1.1 + s * 2.4)}" opacity="${round(0.25 + s * 0.75)}"/>`,
      );
    }
  });
  return `<svg class="glyph" viewBox="0 0 112 64" aria-hidden="true" focusable="false"><g class="glyph-dots">${dots.join("")}</g></svg>`;
}

/** Feature card marker: three dots growing toward the sweep, as in the logo's trail. */
export function trail(echo = false) {
  return `<svg class="trail" viewBox="0 0 34 10" aria-hidden="true" focusable="false"><circle cx="4" cy="5" r="1.6" opacity=".35"/><circle cx="14" cy="5" r="2.4" opacity=".6"/><circle class="${echo ? "trail-echo" : ""}" cx="26" cy="5" r="3.6"/></svg>`;
}
