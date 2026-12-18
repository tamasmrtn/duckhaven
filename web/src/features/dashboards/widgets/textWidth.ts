/**
 * How wide a character of 11px tick text is, by kind. Digits and the currency
 * sign count at the face's full width, capitals and m wider still, so a gutter
 * sized from this holds "$40K" whole; a flat per-character guess cut its "$".
 */
function charWidth(char: string): number {
  if (/[0-9$]/.test(char)) return 7;
  if (/[MWmw]/.test(char)) return 10;
  if (/[A-Z]/.test(char)) return 8;
  if (/[a-z]/.test(char)) return 6.2;
  if (/[\s.,:;'|!]/.test(char)) return 3.5;
  return 7;
}

/** What the axis keeps beside its widest tick: the tick margin and some slack. */
export const TICK_GUTTER = 12;

export function textWidth(text: string): number {
  return Math.ceil([...text].reduce((sum, c) => sum + charWidth(c), 0));
}
