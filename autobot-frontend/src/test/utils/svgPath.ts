// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// Measures SVG path data in tests: the extent of the drawn line, curves and arcs
// included, since reading the numbers says nothing about where a curve goes.

const STEPS = 64
const ARGS: Record<string, number> = { M: 2, L: 2, H: 1, V: 1, C: 6, S: 4, Q: 4, T: 2, A: 7, Z: 0 }

type Point = [number, number]
interface Segment { cmd: string; args: number[] }

/** Splits path data into commands. Arc flags are single digits that may be packed. */
function segments(d: string): Segment[] {
  const out: Segment[] = []
  const number = /[\s,]*(-?(?:\d*\.\d+|\d+\.?)(?:e[-+]?\d+)?)/iy
  const flag = /[\s,]*([01])/y
  const command = /[\s,]*([a-z])/iy
  let at = 0
  let cmd = ''
  const read = (pattern: RegExp): string | undefined => {
    pattern.lastIndex = at
    const found = pattern.exec(d)
    if (!found) return undefined
    at = pattern.lastIndex
    return found[1]
  }
  while (d.slice(at).trim() !== '') {
    const before = at
    cmd = read(command) ?? cmd
    const count = ARGS[cmd.toUpperCase()]
    if (count === undefined) throw new Error(`unknown command in "${d}"`)
    const args = Array.from({ length: count }, (_, i) => {
      const value = read(cmd.toUpperCase() === 'A' && (i === 3 || i === 4) ? flag : number)
      if (value === undefined) throw new Error(`missing argument of ${cmd} in "${d}"`)
      return Number(value)
    })
    // A command without arguments (z) followed by numbers would never advance.
    if (at === before) throw new Error(`stray data at ${at} in "${d}"`)
    out.push({ cmd, args })
    // Further pairs after a moveto are linetos.
    if (cmd === 'M') cmd = 'L'
    if (cmd === 'm') cmd = 'l'
  }
  return out
}

function bezier(points: Point[]): Point[] {
  return Array.from({ length: STEPS + 1 }, (_, step) => {
    const t = step / STEPS
    let level = points
    while (level.length > 1) {
      level = level.slice(1).map(([x, y], i): Point => [level[i][0] + (x - level[i][0]) * t, level[i][1] + (y - level[i][1]) * t])
    }
    return level[0]
  })
}

/** Endpoint to centre form, as in the SVG specification, then sampled. */
function arc(from: Point, args: number[], to: Point): Point[] {
  const [rawRx, rawRy, rotation, large, sweep] = args
  let rx = Math.abs(rawRx)
  let ry = Math.abs(rawRy)
  if (!rx || !ry) return [from, to]
  const phi = (rotation * Math.PI) / 180
  const [cos, sin] = [Math.cos(phi), Math.sin(phi)]
  const dx = (from[0] - to[0]) / 2
  const dy = (from[1] - to[1]) / 2
  const x = cos * dx + sin * dy
  const y = cos * dy - sin * dx
  const grow = Math.max(1, Math.hypot(x / rx, y / ry))
  rx *= grow
  ry *= grow
  const below = rx * rx * y * y + ry * ry * x * x
  const factor = (large === sweep ? -1 : 1) * Math.sqrt(Math.max(0, rx * rx * ry * ry - below) / (below || 1))
  const [cx, cy] = [(factor * rx * y) / ry, (-factor * ry * x) / rx]
  const start = Math.atan2((y - cy) / ry, (x - cx) / rx)
  let delta = Math.atan2((-y - cy) / ry, (-x - cx) / rx) - start
  if (sweep && delta < 0) delta += 2 * Math.PI
  if (!sweep && delta > 0) delta -= 2 * Math.PI
  const centre: Point = [cos * cx - sin * cy + (from[0] + to[0]) / 2, sin * cx + cos * cy + (from[1] + to[1]) / 2]
  return Array.from({ length: STEPS + 1 }, (_, step): Point => {
    const angle = start + (delta * step) / STEPS
    const [ex, ey] = [rx * Math.cos(angle), ry * Math.sin(angle)]
    return [centre[0] + cos * ex - sin * ey, centre[1] + sin * ex + cos * ey]
  })
}

interface Pen { at: Point; start: Point; cubic?: Point; quad?: Point }

/** Draws one segment: returns the points on it and moves the pen. */
function draw(pen: Pen, { cmd, args }: Segment): Point[] {
  const kind = cmd.toUpperCase()
  const from = pen.at
  const [ox, oy] = cmd === kind ? [0, 0] : from
  const pair = (i: number): Point => [args[i] + ox, args[i + 1] + oy]
  const mirror = (control?: Point): Point => (control ? [2 * from[0] - control[0], 2 * from[1] - control[1]] : from)
  let to: Point
  let points: Point[]
  let cubic: Point | undefined
  let quad: Point | undefined
  if (kind === 'Z') to = pen.start
  else if (kind === 'H') to = [args[0] + ox, from[1]]
  else if (kind === 'V') to = [from[0], args[0] + oy]
  else to = pair(args.length - 2)
  if (kind === 'C' || kind === 'S') {
    cubic = pair(args.length - 4)
    points = bezier([from, kind === 'C' ? pair(0) : mirror(pen.cubic), cubic, to])
  } else if (kind === 'Q' || kind === 'T') {
    quad = kind === 'Q' ? pair(0) : mirror(pen.quad)
    points = bezier([from, quad, to])
  } else if (kind === 'A') points = arc(from, args, to)
  else points = [to]
  Object.assign(pen, { at: to, start: kind === 'M' ? to : pen.start, cubic, quad })
  return points
}

export function bounds(d: string): { minX: number; minY: number; maxX: number; maxY: number } {
  const pen: Pen = { at: [0, 0], start: [0, 0] }
  const points = segments(d).flatMap((segment) => draw(pen, segment))
  const xs = points.map(([x]) => x)
  const ys = points.map(([, y]) => y)
  return { minX: Math.min(...xs), minY: Math.min(...ys), maxX: Math.max(...xs), maxY: Math.max(...ys) }
}
