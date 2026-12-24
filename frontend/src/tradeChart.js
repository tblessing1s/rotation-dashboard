// Pure helpers behind the Day Trader chart (components/TradeChart.jsx).

const MINUTE = 60000;

/** The candles with the latest price folded in, so the last candle moves between
 *  history refreshes. A new candle is started when its time has come. */
export function withLivePrice(candles, price, minutes, now = Date.now()) {
  if (!candles.length || !price || !minutes) return candles;
  const last = candles[candles.length - 1];
  const t = Math.floor(now / (minutes * MINUTE)) * minutes * MINUTE;
  if (t > last.t) {
    return [...candles, { ...last, t, o: price, h: price, l: price, c: price, v: last.v == null ? null : 0 }];
  }
  return [...candles.slice(0, -1), { ...last, h: Math.max(last.h, price), l: Math.min(last.l, price), c: price }];
}

/** Low and high to draw. A level (entry, stop, target) stretches the range only if
 *  it is near; a far one would flatten the candles, so it is left off. */
export function priceRange(candles, levels = []) {
  let lo = Math.min(...candles.map((c) => c.l));
  let hi = Math.max(...candles.map((c) => c.h));
  const span = Math.max(hi - lo, hi * 0.0002);
  const near = levels.filter((v) => v != null && v >= lo - span * 0.6 && v <= hi + span * 0.6);
  lo = Math.min(lo, ...near);
  hi = Math.max(hi, ...near);
  const pad = Math.max(hi - lo, span) * 0.06;
  return [lo - pad, hi + pad];
}

/** Roughly how much of a candle's volume was buying, from where it closed between its
 *  low and high. An estimate: candles don't say who started each trade. */
export function buyShare({ h, l, c }) {
  return h > l ? (c - l) / (h - l) : 0.5;
}

const cents = (n) => Math.round(n * 1e4) / 1e4;

/** The combined read with its cap distances, room and target worked out from the price
 *  on screen: the server's are from the last chart refresh. Same rules as
 *  backend/practice_outlook.py ``read``. A cap price has got to is ``reached``. */
export function liveOutlook(outlook, read, price) {
  if (!outlook || !read || !price) return outlook;
  const move = (cap, way) => {
    if (!cap) return cap;
    const room = cents((cap.price - price) * way);
    return { ...cap, room: Math.max(0, room), reached: room <= 0 };
  };
  const ceiling = move(outlook.ceiling, 1), floor = move(outlook.floor, -1);
  const cap = read.direction === "up" ? ceiling : read.direction === "down" ? floor : null;
  const { stop, target } = read, { tick } = outlook;
  const short = cap ? cents((Math.floor(cents(cap.room / tick)) - 1) * tick) : null;
  const before = short != null && stop <= short && short < target;
  return {
    ...outlook, ceiling, floor,
    room: !cap ? null : cap.room < stop ? "tight" : cap.room < target ? "some" : "open",
    exits: { stop, target: before ? short : target, before_cap: before },
  };
}

/** Label heights kept at least ``gap`` apart, in the order given. */
export function spread(ys, gap) {
  const order = ys.map((_, i) => i).sort((a, b) => ys[a] - ys[b]);
  const out = [...ys];
  for (let k = 1; k < order.length; k++) out[order[k]] = Math.max(out[order[k]], out[order[k - 1]] + gap);
  return out;
}

/** Round axis values inside [lo, hi]. */
export function priceTicks(lo, hi, count = 5) {
  const raw = (hi - lo) / count;
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw);
  const out = [];
  for (let i = Math.ceil(lo / step); i * step <= hi; i++) out.push(Number((i * step).toFixed(6)));
  return out;
}

/** Index of the candle a moment falls in, or -1 when it is before the first one. */
export function candleAt(candles, ms) {
  for (let i = candles.length - 1; i >= 0; i--) if (candles[i].t <= ms) return i;
  return -1;
}
