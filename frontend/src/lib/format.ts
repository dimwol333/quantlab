// Display formatting. Prices stay as the API's decimal strings; ratios become percentages.

export const pct = (x: number | null | undefined, digits = 1): string =>
  x === null || x === undefined || !Number.isFinite(x) ? "—" : `${(x * 100).toFixed(digits)}%`;

export const num = (x: number | null | undefined, digits = 2): string =>
  x === null || x === undefined || !Number.isFinite(x) ? "—" : x.toFixed(digits);

export const signed = (x: number, digits = 3): string => `${x >= 0 ? "+" : ""}${x.toFixed(digits)}`;

export const dateTime = (iso: string | null | undefined): string =>
  iso ? new Date(iso).toISOString().replace("T", " ").slice(0, 16) + "Z" : "—";

export const day = (iso: string | null | undefined): string => (iso ? iso.slice(0, 10) : "—");

export const money = (x: string | number | null | undefined, ccy = ""): string => {
  if (x === null || x === undefined) return "—";
  const v = typeof x === "string" ? Number(x) : x;
  if (!Number.isFinite(v)) return "—";
  return `${v.toLocaleString("en-US", { maximumFractionDigits: 2 })}${ccy ? ` ${ccy}` : ""}`;
};

/** Trims trailing zeros of an API decimal string ("1.0850000000" -> "1.085"). */
export const price = (x: string | null | undefined): string => {
  if (x === null || x === undefined) return "—";
  return x.includes(".") ? x.replace(/0+$/, "").replace(/\.$/, "") : x;
};

export const biasClass = (bias: string): string =>
  ["BULLISH", "LONG", "VALIDATED", "APPROVED"].includes(bias)
    ? "pos"
    : ["BEARISH", "SHORT", "REJECTED", "NOT APPROVED"].includes(bias)
      ? "neg"
      : "neutral";
