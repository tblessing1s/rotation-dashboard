// The Day Trader's "Think it through" card: the chart's own read put as the questions to
// ask before a trade, in order. Pure, zero authority — it explains, nothing trades on it.

const px = (n) => n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const OTHER = { up: "down", down: "up" };
const list = (xs, word) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")}${xs.length > 2 ? "," : ""} ${word} ${xs[xs.length - 1]}`);
const lower = (s) => (/^(EMA|VWAP)/.test(s) ? s : s[0].toLowerCase() + s.slice(1));

// What has to happen for one direction test to point ``way``.
function needs(check, way, vwap) {
  const over = way === "up" ? "above" : "below";
  if (check.id === "vwap") return vwap == null ? null : `a candle closing ${over} VWAP (${px(vwap)})`;
  return check.id === "cross" ? `EMA 9 crossing ${over} EMA 20` : `EMA 20 starting to ${way === "up" ? "rise" : "fall"}`;
}

/** {verdict, tone, steps: [{q, a}]} or null. ``outlook`` is tradeChart.js' live one,
 *  ``last`` the candle on screen, ``bigger`` {label, direction} the next chart size up,
 *  ``position`` {side: "long"|"short", stop}, ``shorts`` whether a drop can be traded. */
export function think({ read, outlook, last, frame, bigger, position, shorts, unit }) {
  if (!read || !outlook || !last) return null;
  const way = read.direction, mixed = way === "mixed";
  const side = way === "up" ? "long" : "short";
  const cap = way === "up" ? outlook.ceiling : outlook.floor;
  const steps = [];
  const clash = !mixed && bigger?.direction === OTHER[way];

  if (position) {
    const agrees = !mixed && side === position.side;
    steps.push({ q: "Your open trade", a: (agrees ? `You're ${position.side} and this chart agrees. Let your stop and target do the work.`
      : `You're ${position.side} and this chart ${mixed ? "no longer backs it" : "points the other way"}. Ask yourself: would I open this trade right now? If not, that's a reason to get out or move the stop closer.`)
      + (position.stop == null ? " It has no stop, so set one." : "") });
  }

  if (bigger) {
    steps.push({ q: `Which way is the bigger chart (${bigger.label}) going?`,
      a: bigger.direction === "mixed" ? "Mixed. It isn't helping either side."
        : `${bigger.direction === "up" ? "Up" : "Down"}. ${mixed ? "This chart hasn't lined up with it yet." : clash ? `This ${frame} chart points ${way}, so you'd be trading against it. Be pickier than usual, or skip it.` : "Both point the same way, which is what you want."}` });
  }

  const against = mixed ? [] : outlook.votes.filter((v) => v.up === (way !== "up")).map((v) => lower(v.up ? v.yes : v.no));
  const backing = outlook.votes.filter((v) => v.up === true).map((v) => lower(v.yes));
  const dragging = outlook.votes.filter((v) => v.up === false).map((v) => lower(v.no));
  steps.push({ q: `What does this ${frame} chart say?`, a: mixed
    ? `It's mixed. ${[backing.length && `For up: ${list(backing, "and")}.`, dragging.length && `For down: ${list(dragging, "and")}.`].filter(Boolean).join(" ")}`
    : `${way === "up" ? "Up" : "Down"}, with ${outlook[way]} of ${outlook.up + outlook.down} signs agreeing. ${against.length ? `Against it: ${list(against, "and")}.` : "Nothing is against it."}` });

  if (!mixed && (shorts || way === "up")) {
    steps.push({ q: "Is there room to make money?", a: !cap ? "No level is in the way that this chart can see."
      : cap.reached ? `No. Price is at the ${way === "up" ? "ceiling" : "floor"} (${px(cap.price)}) now. See whether it holds or breaks first.`
        : `${outlook.room === "tight" ? "Not much" : outlook.room === "some" ? "Some" : "Yes"}. It's ${px(cap.room)} to ${px(cap.price)} (${cap.names.join(" + ")}), and a normal stop risks ${px(read.stop)}.${outlook.room === "tight" ? " You'd risk more than you're likely to gain before that level." : ""}` });
    const run = last.ema9 == null ? null : (last.c - last.ema9) * (way === "up" ? 1 : -1);
    steps.push({ q: "Is now the time?", a: read.setup ? `There's a ${side} entry on the last finished candle, at ${px(read.setup.price)}. If price has already left it, let it go.`
      : run != null && run <= 0 ? `Almost. Price has pulled back to EMA 9 (${px(last.ema9)}). Wait for a candle that closes back ${way === "up" ? "above" : "below"} it.`
        : `Not yet. Wait for a pullback to EMA 9${last.ema9 == null ? "" : ` (${px(last.ema9)})`} that closes back ${way}.${run != null && run > read.stop ? ` Price is ${px(run)} past it, so getting in here is chasing.` : ""}` });
  }

  const checks = read.checks;
  if (mixed) {
    const turn = (w) => list(checks.filter((c) => c.up !== (w === "up")).map((c) => needs(c, w, last.vwap)).filter(Boolean), "and");
    steps.push({ q: "What would settle it?", a: `Up needs ${turn("up")}. Down needs ${turn("down")}.` });
  } else {
    steps.push({ q: "What would prove it wrong?", a: `Any one of these ends the ${way} read: ${list(checks.map((c) => needs(c, OTHER[way], last.vwap)).filter(Boolean), "or")}. Decide before you get in, not after.` });
  }

  const rec = read.record;
  if (rec.trades) {
    steps.push({ q: "Has this worked here lately?", a: `The ${rec.trades} entries on these candles averaged ${rec.average >= 0 ? "+" : "−"}${px(Math.abs(rec.average))} ${unit}${rec.trades < 30 ? ". That's too few to trust" : rec.average < 0 ? ". That's a losing record, so don't trade on the entry marks alone" : ""}.` });
  }

  let verdict, tone = "wait";
  if (mixed) verdict = "No clear direction. Standing aside is a choice too.";
  else if (way === "down" && !shorts) verdict = "It's falling, and you can only buy here. Stand aside.";
  else if (clash) verdict = `Careful: it leans ${side}, but the bigger chart disagrees.`;
  else if (outlook.room === "tight") verdict = `It leans ${side}, but there's little room.`;
  else if (read.setup) { verdict = `It leans ${side}, and there's an entry now.`; tone = way; } else { verdict = `It leans ${side}. Wait for a better price.`; tone = way; }
  return { verdict, tone, steps };
}
