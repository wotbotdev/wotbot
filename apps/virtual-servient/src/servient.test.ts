import assert from "node:assert/strict";
import test from "node:test";

import wotCore from "@node-wot/core";

import { registerFactories } from "./servient.js";

test("a Thing cannot reach the files of the servient", () => {
  const servient = new (wotCore as any).Servient();
  registerFactories(servient);

  assert.equal(servient.hasClientFor("http"), true);
  assert.equal(servient.hasClientFor("file"), false);
});
