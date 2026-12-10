import { App, NestedStack } from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import assert from "node:assert/strict";
import test from "node:test";
import { loadIdentities } from "../lib/deployment-identities";
import { OPS_ALERTS_TOPIC_NAME } from "../lib/ops-alerts";
import { PantherMediaExplorerStack } from "../lib/panther-media-explorer-stack";

const ACCOUNT = "000000000000";
const REGION = "us-west-2";

function synthesize() {
  const app = new App();
  const stack = new PantherMediaExplorerStack(app, "PantherMediaExplorer", {
    identities: loadIdentities(ACCOUNT),
    env: { account: ACCOUNT, region: REGION },
    certificateArn: `arn:aws:acm:us-east-1:${ACCOUNT}:certificate/00000000-0000-0000-0000-000000000000`,
    legacyCertificateArn: `arn:aws:acm:us-east-1:${ACCOUNT}:certificate/00000000-0000-0000-0000-000000000000`,
    cognitoDomainPrefix: "example-prefix",
    domainName: "panther.fourmajor.com",
    legacyDomainName: "panther.place",
    hostedZoneId: "Z0000000000000000000",
  });
  const nested = stack.node.findAll().filter((node): node is NestedStack => node instanceof NestedStack);
  return { stack, templates: [stack, ...nested].map(s => Template.fromStack(s).toJSON() as TemplateJson) };
}

interface TemplateJson {
  Resources: Record<string, { Type: string; Properties: Record<string, any> }>;
}

const topicArn = new RegExp(`:sns:${REGION}:${ACCOUNT}:${OPS_ALERTS_TOPIC_NAME}$`);

function resolveArn(value: unknown): string {
  const parts = (value as { "Fn::Join"?: [string, unknown[]] })["Fn::Join"]?.[1] ?? [];
  return parts.map(part => (typeof part === "string" ? part : "")).join("");
}

test("async Lambdas that can fail unnoticed publish failures to the org ops topic", () => {
  const { templates } = synthesize();
  const configs = templates.flatMap(template => Object.entries(template.Resources)
    .filter(([, resource]) => resource.Type === "AWS::Lambda::EventInvokeConfig"));
  // Browse-index writer (EventBridge) and pipeline watch (EventBridge schedule).
  assert.equal(configs.length, 2);
  for (const [id, resource] of configs) {
    const destination = resource.Properties.DestinationConfig.OnFailure.Destination;
    assert.match(resolveArn(destination), topicArn, id);
  }
});

test("the media explorer stack stays within CloudFormation's 500 resource limit", () => {
  const { templates } = synthesize();
  assert.ok(Object.keys(templates[0].Resources).length <= 500, "move new resources into the notifications nested stack");
});
