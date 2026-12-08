export const TIME_GAP: 4;
export class SampleCadence {
  constructor(period?: number);
  observe(time: number, requested?: number): boolean;
}
