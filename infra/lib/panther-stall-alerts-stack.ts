import * as path from "node:path";
import { ArnFormat, Duration, RemovalPolicy, Stack, StackProps, Tags } from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as destinations from "aws-cdk-lib/aws-lambda-destinations";
import * as logs from "aws-cdk-lib/aws-logs";
import { Construct } from "constructs";
import { PYTHON_RUNTIME } from "./lambda-runtimes";
import { opsAlertsTopic } from "./ops-alerts";

/** Fixed so the org ops topic policy can allow it before or after this stack deploys. */
export const STALL_ALERT_ROLE_NAME = "PantherStallAlertRole";
/** SSM SecureString holding the Discord webhook URL. Created by hand; never in this repo. */
export const DISCORD_WEBHOOK_PARAMETER = "/panther/alerts/discord-webhook-url";
/** Name prefixes of the Panther state machines (CDK appends a hash). */
export const WORKFLOW_PREFIXES = [
  "EditorialProcessingWorkflow",
  "ModelProcessingWorkflow",
  "PlaybackProcessingWorkflow",
];

/**
 * Plain-code alerting for stalled or failed Panther workflows: one Lambda, two EventBridge rules,
 * one small on-demand table for once-only alerts. No CloudWatch alarms, metrics or dashboards.
 */
export interface PantherStallAlertsProps extends StackProps {
  /** Job tables and the worker heartbeat table, read to find orphaned records and silent workers. */
  readonly tables: { editorial: dynamodb.ITable; model: dynamodb.ITable; playback: dynamodb.ITable; workshop: dynamodb.ITable };
  /** Optional base URL of the Panther web UI, used to link session pages in failure alerts. */
  readonly publicSiteUrl?: string;
}

export class PantherStallAlertsStack extends Stack {
  constructor(scope: Construct, id: string, props: PantherStallAlertsProps) {
    super(scope, id, props);

    Tags.of(this).add("Project", "Panther");
    Tags.of(this).add("ManagedBy", "AWS-CDK");
    Tags.of(this).add("Environment", "production");

    const state = new dynamodb.Table(this, "AlertState", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      timeToLiveAttribute: "ttl",
      deletionProtection: true,
      removalPolicy: RemovalPolicy.RETAIN,
    });

    const machineArn = (prefix: string, kind: "stateMachine" | "execution", suffix = "") =>
      this.formatArn({
        service: "states", resource: kind, resourceName: prefix + suffix,
        arnFormat: ArnFormat.COLON_RESOURCE_NAME,
      });

    const logGroup = new logs.LogGroup(this, "Logs", { retention: logs.RetentionDays.ONE_WEEK });
    const role = new iam.Role(this, "Role", {
      roleName: STALL_ALERT_ROLE_NAME,
      assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
      description: "Panther stall alerts: read workflow executions, post to Discord and the org ops topic",
    });
    logGroup.grantWrite(role);
    role.addToPolicy(new iam.PolicyStatement({
      sid: "ListStateMachines", actions: ["states:ListStateMachines"], resources: ["*"],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: "ReadPantherExecutions",
      actions: ["states:ListExecutions", "states:GetExecutionHistory", "states:DescribeExecution"],
      resources: WORKFLOW_PREFIXES.flatMap(prefix => [
        machineArn(prefix, "stateMachine", "*"), machineArn(prefix, "execution", "*:*"),
      ]),
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: "ReadDiscordWebhook",
      actions: ["ssm:GetParameter"],
      resources: [this.formatArn({
        service: "ssm", resource: "parameter", resourceName: DISCORD_WEBHOOK_PARAMETER.slice(1),
        arnFormat: ArnFormat.SLASH_RESOURCE_NAME,
      })],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: "DecryptSsmSecureString",
      actions: ["kms:Decrypt"],
      resources: [this.formatArn({ service: "kms", resource: "key", resourceName: "*", arnFormat: ArnFormat.SLASH_RESOURCE_NAME })],
      conditions: { StringEquals: { "kms:ViaService": `ssm.${this.region}.amazonaws.com` } },
    }));
    state.grantReadWriteData(role);
    role.addToPolicy(new iam.PolicyStatement({
      sid: "ReadPipelineTables",
      actions: ["dynamodb:Query", "dynamodb:GetItem"],
      resources: Object.values(props.tables).map(table => table.tableArn),
    }));

    const topic = opsAlertsTopic(this);
    const publicSiteUrl = props.publicSiteUrl ?? this.node.tryGetContext("publicSiteUrl");
    const fn = new lambda.Function(this, "StallAlert", {
      runtime: PYTHON_RUNTIME,
      architecture: lambda.Architecture.ARM_64,
      handler: "stall_alert.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/stall-alert"), {
        exclude: ["**/__pycache__/**", "**/*.pyc"],
      }),
      role,
      logGroup,
      timeout: Duration.seconds(60),
      memorySize: 128,
      environment: {
        STATE_TABLE: state.tableName,
        OPS_TOPIC_ARN: topic.topicArn,
        DISCORD_WEBHOOK_PARAMETER,
        MACHINE_PREFIXES: JSON.stringify(WORKFLOW_PREFIXES),
        REALERT_SECONDS: "43200",
        FAILED_LOOKBACK_SECONDS: "3600",
        EDITORIAL_TABLE: props.tables.editorial.tableName,
        MODEL_TABLE: props.tables.model.tableName,
        PLAYBACK_TABLE: props.tables.playback.tableName,
        WORKSHOP_TABLE: props.tables.workshop.tableName,
        ...(typeof publicSiteUrl === "string" && publicSiteUrl ? { PUBLIC_SITE_URL: publicSiteUrl } : {}),
      },
    });
    // A crash in the alerter itself must still reach the ops webhook.
    fn.configureAsyncInvoke({ onFailure: new destinations.SnsDestination(topic) });
    topic.grantPublish(role);

    new events.Rule(this, "ExecutionFailed", {
      description: "Panther workflow FAILED, TIMED_OUT or ABORTED",
      eventPattern: {
        source: ["aws.states"],
        detailType: ["Step Functions Execution Status Change"],
        detail: {
          status: ["FAILED", "TIMED_OUT", "ABORTED"],
          stateMachineArn: WORKFLOW_PREFIXES.map(prefix => ({ prefix: machineArn(prefix, "stateMachine") })),
        },
      },
      targets: [new targets.LambdaFunction(fn)],
    });
    new events.Rule(this, "StuckCheck", {
      description: "Flag stalled Panther workflows and failed job records",
      schedule: events.Schedule.rate(Duration.minutes(5)),
      targets: [new targets.LambdaFunction(fn)],
    });
  }
}
