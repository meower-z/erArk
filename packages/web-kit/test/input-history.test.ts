import assert from "node:assert/strict";
import test from "node:test";
import {
  createInputHistory,
  INPUT_HISTORY_LIMIT,
  newerInput,
  olderInput,
  rememberInput,
} from "../src/input-history.ts";

test("input history navigates older/newer skipping consecutive duplicates and restoring draft", () => {
  let hist = createInputHistory();
  hist = rememberInput(hist, "0");
  hist = rememberInput(hist, "1");
  hist = rememberInput(hist, "1");

  let step = olderInput(hist, "draft");
  hist = step.state;
  assert.equal(step.text, "1");

  step = olderInput(hist, "1");
  hist = step.state;
  assert.equal(step.text, "0");

  step = olderInput(hist, "0");
  hist = step.state;
  assert.equal(step.text, null);

  step = newerInput(hist);
  hist = step.state;
  assert.equal(step.text, "1");

  step = newerInput(hist);
  hist = step.state;
  assert.equal(step.text, "draft");
  assert.equal(hist.browsing, false);

  for (let i = 0; i < INPUT_HISTORY_LIMIT + 5; i += 1) {
    hist = rememberInput(hist, String(i));
  }
  assert.equal(hist.entries.length, INPUT_HISTORY_LIMIT);
});
