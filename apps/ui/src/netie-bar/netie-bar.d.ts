/**
 * What DMS uses of the element in netie-bar.js. That script comes from Netie Crew (packages/netie_bar)
 * and is never edited here: tests/test_app_switcher_01.py compares it with the sum beside it.
 */
export interface NetieSwitch extends HTMLElement {
  /** Opens Netie Crew's box with this text in it and a link back to `ref`. "" when the list has no Crew. */
  jobAddress(text: string, ref: string): string;
}
