import * as path from "node:path";
import { Duration, Stack } from "aws-cdk-lib";
import { Construct } from "constructs";
import * as api from "aws-cdk-lib/aws-apigatewayv2";
import * as integrations from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as destinations from "aws-cdk-lib/aws-lambda-destinations";
import * as sns from "aws-cdk-lib/aws-sns";
import { opsAlertsTopic } from "./ops-alerts";
import { PYTHON_RUNTIME } from "./lambda-runtimes";

/** Notices, plus failing runs whose Step Functions execution ended without recording it (an abort or
 * timeout). It does not claim work, refresh a login, or start paid generation.
 * It lives in the existing notifications nested stack so the parent stays deployable. */
export class PipelineWatch extends Construct {
  constructor(scope: Construct, id: string, props: {
    api: api.IHttpApi;
    authorizer: api.IHttpRouteAuthorizer;
    workshopTable: dynamodb.ITable;
    jobs: Record<string, dynamodb.ITable>;
    routes: { id: string; path: string; fn: lambda.IFunction }[];
  }) {
    super(scope, id);
    const topic = new sns.Topic(this, "Alerts");
    // Match every state-machine failure in this account. Naming the machines here would
    // cycle the nested stack with the executions that publish into its log group.
    new events.Rule(this, "ExecutionAlert", {
      eventPattern: {
        source: ["aws.states"],
        detailType: ["Step Functions Execution Status Change"],
        detail: { status: ["FAILED", "TIMED_OUT", "ABORTED"] },
      },
      targets: [new targets.SnsTopic(topic)],
    });
    const fn = new lambda.Function(this, "Watch", {
      runtime: PYTHON_RUNTIME,
      architecture: lambda.Architecture.ARM_64,
      handler: "pipeline_watch.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/media-api"), {
        exclude: ["**/__pycache__/**", "**/*.pyc"],
      }),
      timeout: Duration.seconds(60),
      memorySize: 256,
      logGroup: new logs.LogGroup(this, "Logs", { retention: logs.RetentionDays.ONE_WEEK }),
      environment: {
        WORKSHOP_TABLE: props.workshopTable.tableName,
        TOPIC_ARN: topic.topicArn,
        STALE_SECONDS: "1200",
        JOB_TABLES: JSON.stringify(Object.fromEntries(
          Object.entries(props.jobs).map(([kind, table]) => [kind, table.tableName]))),
      },
    });
    // The scheduled and event-driven invocations are asynchronous, so a failure would otherwise
    // go unnoticed. Alert the org ops topic after the default retries are exhausted.
    fn.configureAsyncInvoke({ onFailure: new destinations.SnsDestination(opsAlertsTopic(this)) });
    props.workshopTable.grantReadWriteData(fn);
    for (const table of Object.values(props.jobs)) table.grantReadData(fn);
    // Reconcile: mark a run and its open stages FAILED after its execution ended. UpdateItem only; the
    // conditional update in pipeline_watch never creates items or touches settled ones.
    fn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["dynamodb:UpdateItem"],
      resources: Object.values(props.jobs).map((table) => table.tableArn),
    }));
    const stack = Stack.of(this);
    fn.addToRolePolicy(new iam.PolicyStatement({ actions: ["states:ListStateMachines"], resources: ["*"] }));
    // Named by prefix, not by reference, for the same nested-stack cycle reason as the alert rule above.
    fn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["states:DescribeExecution"],
      resources: ["Editorial", "Model", "Playback"].map(
        (name) => `arn:${stack.partition}:states:${stack.region}:${stack.account}:execution:${name}ProcessingWorkflow*:*`),
    }));
    topic.grantPublish(fn);
    // An ended execution fails its run at once; the schedule below catches any the event missed.
    new events.Rule(this, "ExecutionEnded", {
      eventPattern: {
        source: ["aws.states"],
        detailType: ["Step Functions Execution Status Change"],
        detail: { status: ["FAILED", "TIMED_OUT", "ABORTED"] },
      },
      targets: [new targets.LambdaFunction(fn)],
    });
    new events.Rule(this, "Schedule", {
      schedule: events.Schedule.rate(Duration.minutes(10)),
      targets: [new targets.LambdaFunction(fn)],
    });
    for (const route of props.routes) {
      new api.HttpRoute(this, route.id, {
        httpApi: props.api,
        routeKey: api.HttpRouteKey.with(route.path, api.HttpMethod.POST),
        authorizer: props.authorizer,
        integration: new integrations.HttpLambdaIntegration(route.id + "Integration", route.fn),
      });
    }
  }
}
