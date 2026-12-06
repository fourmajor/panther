import * as lambda from "aws-cdk-lib/aws-lambda";

// Python runtime for every Panther application Lambda.
// aws-cdk-lib 2.268.0 has no PYTHON_3_15 constant, so the runtime is named directly.
// Replace with lambda.Runtime.PYTHON_3_15 once aws-cdk-lib is 2.278.0 or later.
export const PYTHON_RUNTIME = new lambda.Runtime("python3.15", lambda.RuntimeFamily.PYTHON, { supportsInlineCode: true });
