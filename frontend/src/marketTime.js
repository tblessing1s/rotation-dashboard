// Market hours are written in Eastern Time ("Orders go 9:45–3:45 ET …"). Show the
// viewer's own clock next to them, so someone in Central sees 8:45–2:45 too.

const ET = "America/New_York";

function tzOffsetMs(at, timeZone) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    }).formatToParts(at).map((p) => [p.type, p.value]),
  );
  const wall = Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute, +parts.second);
  return wall - Math.floor(at.getTime() / 1000) * 1000;
}

// An Eastern wall-clock time on `day`'s Eastern date, as a Date.
function etInstant(day, hour, minute) {
  const ymd = new Intl.DateTimeFormat("en-CA", { timeZone: ET }).format(day).split("-").map(Number);
  const guess = Date.UTC(ymd[0], ymd[1] - 1, ymd[2], hour, minute);
  return new Date(guess - tzOffsetMs(new Date(guess), ET));
}

// "9:45" in these messages is morning, "3:45" afternoon (market hours only).
const to24 = (h) => (h < 8 ? h + 12 : h);

export function localTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || ET;
  } catch {
    return ET;
  }
}

/** Append the viewer's local time to every "H:MM–H:MM ET" range in `text`.
 *  Unchanged when the viewer is on Eastern time (same offset today). */
export function localizeEt(text, timeZone = localTimeZone(), day = new Date()) {
  if (!text || typeof text !== "string") return text;
  if (tzOffsetMs(day, timeZone) === tzOffsetMs(day, ET)) return text;
  const fmt = new Intl.DateTimeFormat("en-US", { timeZone, hour: "numeric", minute: "2-digit" });
  const zone = new Intl.DateTimeFormat("en-US", { timeZone, timeZoneName: "short" })
    .formatToParts(day).find((p) => p.type === "timeZoneName")?.value || "your time";
  return text.replace(/(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2}) ET/g, (m, h1, m1, h2, m2) => {
    const a = fmt.format(etInstant(day, to24(+h1), +m1));
    const b = fmt.format(etInstant(day, to24(+h2), +m2));
    return `${m} (${a}–${b} ${zone} your time)`;
  });
}

export const localizeAll = (list) => (list || []).map((s) => localizeEt(s));
