import * as fs from "node:fs";
import * as path from "node:path";
import assert from "node:assert/strict";
import test from "node:test";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { PYTHON_RUNTIME } from "../lib/lambda-runtimes";
import {
  LAMBDA_NODEJS_RUNTIME,
  LAMBDA_PYTHON_RUNTIME,
  NODE_MAJOR,
  loadRuntimeTargets,
  parseRuntimeTargets,
  resolveInfraRoot,
} from "../lib/runtime-targets";

test("runtime-targets.json drives the Lambda runtimes", () => {
  const targets = loadRuntimeTargets();
  assert.match(targets.python, /^python3\.\d+$/);
  assert.match(targets.nodejs, /^nodejs\d+\.x$/);
  assert.equal(LAMBDA_PYTHON_RUNTIME.name, targets.python);
  assert.equal(LAMBDA_PYTHON_RUNTIME.family, lambda.RuntimeFamily.PYTHON);
  assert.equal(LAMBDA_NODEJS_RUNTIME.name, targets.nodejs);
  assert.equal(LAMBDA_NODEJS_RUNTIME.family, lambda.RuntimeFamily.NODEJS);
  assert.equal(PYTHON_RUNTIME, LAMBDA_PYTHON_RUNTIME);
});

test("the Node major in runtime-targets.json matches .nvmrc", () => {
  const nvmrc = fs.readFileSync(path.join(resolveInfraRoot(), "..", ".nvmrc"), "utf8").trim();
  assert.match(nvmrc, /^\d+$/);
  assert.equal(NODE_MAJOR, Number.parseInt(nvmrc, 10));
});

test("malformed runtime targets are rejected", () => {
  assert.throws(() => parseRuntimeTargets("not json"), /Invalid JSON/);
  assert.throws(() => parseRuntimeTargets("[]"), /expected a JSON object/);
  assert.throws(() => parseRuntimeTargets('{"nodejs":"nodejs26.x","python":"python3"}'), /"python"/);
  assert.throws(() => parseRuntimeTargets('{"nodejs":"node26","python":"python3.15"}'), /"nodejs"/);
});
