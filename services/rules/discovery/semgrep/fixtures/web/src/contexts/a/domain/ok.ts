// ok: domain-world-io-ts
import { clamp } from "./math";
// ok: domain-world-io-ts
import pathUtils from "path-utils";
// ok: domain-world-calls-ts
const read = (clock: { now(): number }) => clock.now();
// ok: domain-time-random-ts
const plus = (now: number) => now + 1;
// ok: domain-time-random-ts
const epoch = new Date(0);
// ok: domain-world-calls-ts
const text = "fetch(...) is only a word here";
export { clamp, pathUtils, read, plus, epoch, text };
