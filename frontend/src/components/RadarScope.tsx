/**
 * Decorative halftone radar scope for the M8 radar band.
 *
 * Draws the Halftone Sweep brand language at page scale: dots on five rings whose
 * size and opacity fade behind the sweep, quiet blips for watched items and vermilion
 * echoes for what changed. Purely decorative (`aria-hidden`); every number it hints
 * at is also printed as text in the band's stat strip.
 */

const RING_COUNT = 5;
const RING_STEP = 18;
const SWEEP_ANGLE = (-40 * Math.PI) / 180;
const FADE_SPAN = Math.PI * 1.4;
export const MAX_SCOPE_MARKS = 12;
const MAX_MARKS = MAX_SCOPE_MARKS;

export interface RadarScopeMark {
  readonly key: string;
}

export interface RadarScopeProps {
  readonly blips?: readonly RadarScopeMark[];
  readonly echoes?: readonly RadarScopeMark[];
  readonly className?: string;
}

interface Point {
  readonly x: number;
  readonly y: number;
}

/** FNV-1a: stable, dependency-free placement so marks never jump between renders. */
function hashKey(key: string): number {
  let hash = 0x811c9dc5;
  for (let i = 0; i < key.length; i += 1) {
    hash ^= key.charCodeAt(i);
    hash = Math.imul(hash, 0x01000193);
  }
  return hash >>> 0;
}

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

/** Angular distance travelled since the sweep passed `angle`, in [0, 2π). */
function behindSweep(angle: number): number {
  let delta = (SWEEP_ANGLE - angle) % (2 * Math.PI);
  if (delta < 0) {
    delta += 2 * Math.PI;
  }
  return delta;
}

interface Dot extends Point {
  readonly r: number;
  readonly opacity: number;
}

function buildDots(): readonly Dot[] {
  const dots: Dot[] = [];
  for (let ring = 1; ring <= RING_COUNT; ring += 1) {
    const radius = ring * RING_STEP;
    const count = Math.round(radius * 0.62);
    for (let k = 0; k < count; k += 1) {
      const angle = (k / count) * 2 * Math.PI - Math.PI;
      const fade = Math.max(0, 1 - behindSweep(angle) / FADE_SPAN);
      dots.push({
        x: round(radius * Math.cos(angle)),
        y: round(radius * Math.sin(angle)),
        r: round(0.7 + fade * 2.6),
        opacity: round(0.22 + fade * 0.78),
      });
    }
  }
  return dots;
}

const DOTS = buildDots();

/**
 * Echoes sit in the arc the sweep has just crossed (fresh signal); blips spread around
 * the whole scope. Rings 2..5 keep marks clear of the centre.
 */
function placeMark(key: string, freshArcOnly: boolean): Point {
  const hash = hashKey(key);
  const ring = 2 + (hash % (RING_COUNT - 1));
  const fraction = ((hash >>> 8) % 1000) / 1000;
  const angle = freshArcOnly
    ? SWEEP_ANGLE - 0.25 - fraction * (Math.PI * 0.75)
    : fraction * 2 * Math.PI;
  const radius = ring * RING_STEP;
  return { x: round(radius * Math.cos(angle)), y: round(radius * Math.sin(angle)) };
}

export function RadarScope({ blips = [], echoes = [], className }: RadarScopeProps) {
  const sweepEnd = {
    x: round(RING_COUNT * RING_STEP * 1.06 * Math.cos(SWEEP_ANGLE)),
    y: round(RING_COUNT * RING_STEP * 1.06 * Math.sin(SWEEP_ANGLE)),
  };

  return (
    <svg
      className={className === undefined ? "radar-scope" : `radar-scope ${className}`}
      viewBox="-100 -100 200 200"
      aria-hidden="true"
      focusable="false"
      data-radar-scope="true"
    >
      <g className="radar-scope-sweep">
        {DOTS.map((dot, index) => (
          <circle
            key={index}
            className="radar-scope-dot"
            cx={dot.x}
            cy={dot.y}
            r={dot.r}
            opacity={dot.opacity}
          />
        ))}
        <line className="radar-scope-beam" x1={0} y1={0} x2={sweepEnd.x} y2={sweepEnd.y} />
      </g>

      {blips.slice(0, MAX_MARKS).map((mark) => {
        const point = placeMark(mark.key, false);
        return (
          <circle
            key={`b-${mark.key}`}
            className="radar-scope-blip"
            cx={point.x}
            cy={point.y}
            r={3.2}
          />
        );
      })}

      {echoes.slice(0, MAX_MARKS).map((mark) => {
        const point = placeMark(mark.key, true);
        return (
          <g key={`e-${mark.key}`} className="radar-scope-echo">
            <circle className="radar-scope-echo-halo" cx={point.x} cy={point.y} r={9} />
            <circle className="radar-scope-echo-core" cx={point.x} cy={point.y} r={4.6} />
          </g>
        );
      })}

      <circle className="radar-scope-centre" cx={0} cy={0} r={4} />
    </svg>
  );
}
