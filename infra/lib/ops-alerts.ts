import { Stack } from "aws-cdk-lib";
import * as sns from "aws-cdk-lib/aws-sns";
import { Construct } from "constructs";

/** Name of the organization-wide operational alert topic (owned by the org infrastructure, not this repo). */
export const OPS_ALERTS_TOPIC_NAME = "aws-org-ops-alerts";

/**
 * Imported org alert topic in this stack's account and region.
 *
 * Lambda async on-failure destinations publish as the function's execution role, so the
 * destination grants that role sns:Publish. The topic owner must also allow the role in the
 * topic policy. Nothing is created here; an imported topic costs nothing.
 */
export function opsAlertsTopic(scope: Construct): sns.ITopic {
  const topicArn = Stack.of(scope).formatArn({ service: "sns", resource: OPS_ALERTS_TOPIC_NAME });
  return sns.Topic.fromTopicArn(scope, "OpsAlertsTopic", topicArn);
}
