import { App, Stack } from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import { Template } from "aws-cdk-lib/assertions";
import assert from "node:assert/strict";
import test from "node:test";
import { PantherStallAlertsStack, STALL_ALERT_ROLE_NAME } from "../lib/panther-stall-alerts-stack";

const template = () => {
  const app = new App();
  const env = { account: "000000000000", region: "us-west-2" };
  const source = new Stack(app, "Source", { env });
  const table = (name: string) => dynamodb.Table.fromTableName(source, name, name);
  const tables = { editorial: table("ed"), model: table("mo"), playback: table("pl"), workshop: table("wo") };
  return Template.fromStack(new PantherStallAlertsStack(app, "StallAlerts", { env, tables }));
};

test("stall alerts are plain Lambda, EventBridge and one on-demand table: no alarms or paid monitoring", () => {
  const t = template();
  for (const type of ["AWS::CloudWatch::Alarm", "AWS::CloudWatch::Dashboard", "AWS::Logs::MetricFilter"]) {
    t.resourceCountIs(type, 0);
  }
  t.resourceCountIs("AWS::Lambda::Function", 1);
  t.hasResourceProperties("AWS::DynamoDB::Table", { BillingMode: "PAY_PER_REQUEST" });
  t.hasResourceProperties("AWS::Logs::LogGroup", { RetentionInDays: 7 });
  t.hasResourceProperties("AWS::IAM::Role", { RoleName: STALL_ALERT_ROLE_NAME });
});

test("one rule watches failed, timed-out and aborted Panther runs; one schedule checks for stalls", () => {
  const t = template();
  const rules = Object.values(t.findResources("AWS::Events::Rule")).map(r => r.Properties);
  const pattern = rules.find(r => r.EventPattern)!.EventPattern;
  assert.deepEqual(pattern.detail.status, ["FAILED", "TIMED_OUT", "ABORTED"]);
  assert.equal(pattern.detail.stateMachineArn.length, 3);
  assert.ok(rules.some(r => r.ScheduleExpression === "rate(15 minutes)"));
});

test("alerts publish to the org ops topic, including crashes of the alerter itself", () => {
  const t = template();
  t.hasResourceProperties("AWS::Lambda::EventInvokeConfig", {
    DestinationConfig: { OnFailure: { Destination: { "Fn::Join": ["", [
      "arn:", { Ref: "AWS::Partition" }, ":sns:us-west-2:000000000000:aws-org-ops-alerts"]] } } },
  });
});
