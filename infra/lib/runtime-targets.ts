import * as fs from "node:fs";
import * as path from "node:path";
import * as lambda from "aws-cdk-lib/aws-lambda";

// Single source of truth for the Lambda runtimes Panther's own functions use.
// Modeled on fourmajor/aws-org-infra lib/runtime-targets.ts. A runtime bump is a
// one-line change to infra/runtime-targets.json and does not wait for a new
// aws-cdk-lib constant.

export const NODEJS_RUNTIME_PATTERN = /^nodejs(\d+)\.x$/;
export const PYTHON_RUNTIME_PATTERN = /^python3\.\d+$/;

export interface RuntimeTargets {
  readonly nodejs: string;
  readonly python: string;
}

// infra/lib -> infra, and infra/dist/lib -> infra.
export function resolveInfraRoot(): string {
  const parentDir = path.resolve(__dirname, "..");
  return path.basename(parentDir) === "dist" ? path.resolve(parentDir, "..") : parentDir;
}

export function resolveRuntimeTargetsPath(): string {
  return path.join(resolveInfraRoot(), "runtime-targets.json");
}

export function parseRuntimeTargets(raw: string, sourcePath = "runtime-targets.json"): RuntimeTargets {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    throw new Error(`Invalid JSON in ${sourcePath}: ${message}`);
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new Error(`Invalid ${sourcePath}: expected a JSON object`);
  }
  const { nodejs, python } = parsed as Record<string, unknown>;
  if (typeof nodejs !== "string" || !NODEJS_RUNTIME_PATTERN.test(nodejs)) {
    throw new Error(`Invalid "nodejs" runtime target in ${sourcePath}: expected /^nodejs\\d+\\.x$/, got ${JSON.stringify(nodejs)}`);
  }
  if (typeof python !== "string" || !PYTHON_RUNTIME_PATTERN.test(python)) {
    throw new Error(`Invalid "python" runtime target in ${sourcePath}: expected /^python3\\.\\d+$/, got ${JSON.stringify(python)}`);
  }
  return { nodejs, python };
}

export function loadRuntimeTargets(filePath = resolveRuntimeTargetsPath()): RuntimeTargets {
  let raw: string;
  try {
    raw = fs.readFileSync(filePath, "utf8");
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    throw new Error(`Failed to read runtime targets from ${filePath}: ${message}`);
  }
  return parseRuntimeTargets(raw, filePath);
}

export const RUNTIME_TARGETS: RuntimeTargets = loadRuntimeTargets();
export const NODE_MAJOR: number = Number.parseInt(NODEJS_RUNTIME_PATTERN.exec(RUNTIME_TARGETS.nodejs)![1], 10);

export const LAMBDA_NODEJS_RUNTIME = new lambda.Runtime(RUNTIME_TARGETS.nodejs, lambda.RuntimeFamily.NODEJS, { supportsInlineCode: true });
export const LAMBDA_PYTHON_RUNTIME = new lambda.Runtime(RUNTIME_TARGETS.python, lambda.RuntimeFamily.PYTHON, { supportsInlineCode: true });
