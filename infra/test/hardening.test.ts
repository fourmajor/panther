import { App, NestedStack } from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import assert from "node:assert/strict";
import test from "node:test";
import { loadIdentities } from "../lib/deployment-identities";
import { PantherMediaExplorerStack } from "../lib/panther-media-explorer-stack";

interface TemplateJson {
  Resources: Record<string, { Type: string; DeletionPolicy?: string; Properties: Record<string, any> }>;
}

function synthesize() {
  const app = new App();
  const stack = new PantherMediaExplorerStack(app, "PantherMediaExplorer", {
    identities: loadIdentities("000000000000"),
    env: { account: "000000000000", region: "us-west-2" },
    certificateArn: "arn:aws:acm:us-east-1:000000000000:certificate/00000000-0000-0000-0000-000000000000",
    legacyCertificateArn: "arn:aws:acm:us-east-1:000000000000:certificate/00000000-0000-0000-0000-000000000000",
    cognitoDomainPrefix: "example-prefix",
    domainName: "panther.fourmajor.com",
    legacyDomainName: "panther.place",
    hostedZoneId: "Z0000000000000000000",
  });
  const nested = stack.node.findAll().filter((node): node is NestedStack => node instanceof NestedStack);
  return [stack, ...nested].map(s => Template.fromStack(s).toJSON() as TemplateJson);
}

const ofType = (templates: TemplateJson[], type: string) =>
  templates.flatMap(template => Object.entries(template.Resources).filter(([, r]) => r.Type === type));

test("every DynamoDB table, including the nested stack's, has deletion protection and is retained", () => {
  const tables = ofType(synthesize(), "AWS::DynamoDB::Table");
  assert.ok(tables.length >= 15);
  for (const [id, table] of tables) {
    assert.equal(table.Properties.DeletionProtectionEnabled, true, id);
    assert.equal(table.DeletionPolicy, "Retain", id);
  }
});

test("the user pool is deletion protected and keeps optional TOTP MFA without SMS", () => {
  const [[, pool]] = ofType(synthesize(), "AWS::Cognito::UserPool");
  assert.equal(pool.Properties.DeletionProtection, "ACTIVE");
  assert.equal(pool.Properties.MfaConfiguration, "OPTIONAL");
  assert.deepEqual(pool.Properties.EnabledMfas, ["SOFTWARE_TOKEN_MFA"]);
  assert.equal(pool.DeletionPolicy, "Retain");
});

test("the site distribution accepts TLS 1.3 only", () => {
  const [[, distribution]] = ofType(synthesize(), "AWS::CloudFront::Distribution");
  assert.equal(distribution.Properties.DistributionConfig.ViewerCertificate.MinimumProtocolVersion, "TLSv1.3_2025");
});

test("Lambda log groups expire within a week, except workflow execution logs", () => {
  const groups = ofType(synthesize(), "AWS::Logs::LogGroup");
  const monthly = groups.filter(([, group]) => group.Properties.RetentionInDays === 30);
  assert.deepEqual(monthly.map(([id]) => id.replace(/[0-9A-F]{8}$/, "")), ["ExecutionLogs"]);
  for (const [id, group] of groups) {
    assert.ok([7, 30].includes(group.Properties.RetentionInDays), id);
  }
});
