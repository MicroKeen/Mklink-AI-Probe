// A visual boundary on original sample times. Never put this bit on the wire
// or count it as lost data. All periods use the caller's timestamp unit.
export const TIME_GAP = 4;

export class SampleCadence {
  constructor(period = 0) {
    this.previous = NaN;
    this.a = this.b = this.c = period;
  }

  observe(time, requested = 0) {
    const delta = time - this.previous;
    this.previous = time;
    if (!(delta > 0)) return false;
    // Compare with eight times the median of the last three intervals. One
    // isolated pause cannot skew the baseline; a new steady rate is learned.
    const limit = delta / 8;
    const gap = this.c > 0 && limit > requested &&
      (this.a < limit ? this.b < limit || this.c < limit : this.b < limit && this.c < limit);
    this.c = this.b;
    this.b = this.a;
    this.a = delta;
    return gap;
  }
}
