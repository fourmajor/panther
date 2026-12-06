import * as path from "node:path";
import { ArnFormat, CustomResource, Duration, RemovalPolicy, Stack } from "aws-cdk-lib";
import { Construct } from "constructs";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as cr from "aws-cdk-lib/custom-resources";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";

/** Synthetic catalog reader. Not a person, publisher, worker, or migration admin. */
export const VIEWER_USERNAME = "penelope-viewer";
/** SecureString parameters (AWS-managed aws/ssm key). Standard-tier parameters are free. */
export const VIEWER_PARAMETER_NAME = "/panther/viewer-credentials";
export const GRAFANA_USERNAME = "panther-grafana-readonly";
export const GRAFANA_PARAMETER_NAME = "/panther/grafana-cloudwatch-readonly";
/** Retired Secrets Manager names. Read only to move existing values into Parameter Store. */
const LEGACY_SECRET_NAMES = ["panther/viewer-credentials", "panther/grafana-cloudwatch-readonly"];

export function catalogReaders(users: readonly string[], elevated: {
  publishers: readonly string[];
  workers: readonly string[];
  migrationAdmins: readonly string[];
}): string[] {
  for (const list of [elevated.publishers, elevated.workers, elevated.migrationAdmins]) {
    if (list.includes(VIEWER_USERNAME)) {
      throw new Error(`${VIEWER_USERNAME} must stay off publisher, worker, and migration admin lists`);
    }
  }
  return [...new Set([...users, VIEWER_USERNAME])];
}

/** People who can start a browser recording. The synthetic viewer and headless workers stay off this list. */
export function recordingStarters(identities: {
  users: readonly string[];
  passwordBootstrap?: readonly string[];
}): string[] {
  const machines = new Set(identities.passwordBootstrap ?? []);
  const names = identities.users.filter(name => name !== VIEWER_USERNAME && name !== GRAFANA_USERNAME && !machines.has(name));
  if (names.includes(VIEWER_USERNAME)) throw new Error(`${VIEWER_USERNAME} must not record`);
  return names;
}

export function grafanaPolicyStatements(): iam.PolicyStatementProps[] {
  return [
    {
      sid: "CloudWatchMetricsRead",
      actions: [
        "cloudwatch:DescribeAlarms",
        "cloudwatch:DescribeAlarmsForMetric",
        "cloudwatch:GetMetricData",
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:ListMetrics",
      ],
      resources: ["*"],
    },
    {
      sid: "RegionsAndTags",
      actions: ["ec2:DescribeRegions", "ec2:DescribeTags", "tag:GetResources"],
      resources: ["*"],
    },
    {
      sid: "LogGroupList",
      actions: ["logs:DescribeLogGroups"],
      resources: ["*"],
    },
  ];
}

/** Reader sign-in and the Grafana CloudWatch key. Values stay in SecureString parameters. */
export class ReadOnlyAccess extends Construct {
  readonly grafanaUser: iam.User;

  constructor(scope: Construct, id: string, props: {userPool: cognito.IUserPool}) {
    super(scope, id);
    const code = lambda.Code.fromAsset(path.join(__dirname, "../../lambda/read-only-access"), {
      exclude: ["**/__pycache__/**", "**/*.pyc"],
    });
    const viewerFn = new lambda.Function(this, "Viewer", {
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: "viewer.handler",
      code,
      timeout: Duration.seconds(30),
      memorySize: 128,
      logGroup: new logs.LogGroup(this, "ViewerLogs", {
        retention: logs.RetentionDays.ONE_WEEK, removalPolicy: RemovalPolicy.DESTROY,
      }),
    });
    const stack = Stack.of(this);
    const parameterArn = (name: string) => stack.formatArn({
      service: "ssm", resource: "parameter", resourceName: name.replace(/^\//, ""),
    });
    const legacySecretArns = LEGACY_SECRET_NAMES.map(name => stack.formatArn({
      service: "secretsmanager", resource: "secret", resourceName: `${name}-*`,
      arnFormat: ArnFormat.COLON_RESOURCE_NAME,
    }));
    // No customer KMS key: the AWS-managed aws/ssm key policy admits account principals via SSM.
    viewerFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["ssm:GetParameter", "ssm:PutParameter"],
      resources: [parameterArn(VIEWER_PARAMETER_NAME)],
    }));
    viewerFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["secretsmanager:GetSecretValue"],
      resources: [legacySecretArns[0]],
    }));
    viewerFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["cognito-idp:AdminGetUser", "cognito-idp:AdminCreateUser", "cognito-idp:AdminSetUserPassword"],
      resources: [props.userPool.userPoolArn],
    }));
    const viewerProvider = new cr.Provider(this, "ViewerProvider", {
      onEventHandler: viewerFn,
      logGroup: new logs.LogGroup(this, "ViewerProviderLogs", {
        retention: logs.RetentionDays.ONE_WEEK, removalPolicy: RemovalPolicy.DESTROY,
      }),
    });
    const viewer = new CustomResource(this, "ViewerAccount", {
      serviceToken: viewerProvider.serviceToken,
      resourceType: "Custom::PantherViewer",
      properties: {
        UserPoolId: props.userPool.userPoolId,
        Username: VIEWER_USERNAME,
        ParameterName: VIEWER_PARAMETER_NAME,
      },
    });
    viewer.applyRemovalPolicy(RemovalPolicy.RETAIN);

    const grafanaUser = this.grafanaUser = new iam.User(this, "GrafanaUser", {
      userName: GRAFANA_USERNAME,
    });
    grafanaUser.applyRemovalPolicy(RemovalPolicy.RETAIN);
    for (const statement of grafanaPolicyStatements()) grafanaUser.addToPolicy(new iam.PolicyStatement(statement));
    const grafanaFn = new lambda.Function(this, "GrafanaKey", {
      runtime: lambda.Runtime.PYTHON_3_13,
      architecture: lambda.Architecture.ARM_64,
      handler: "grafana_key.handler",
      code,
      timeout: Duration.seconds(30),
      memorySize: 128,
      logGroup: new logs.LogGroup(this, "GrafanaKeyLogs", {
        retention: logs.RetentionDays.ONE_WEEK, removalPolicy: RemovalPolicy.DESTROY,
      }),
    });
    const userArn = stack.formatArn({service: "iam", region: "", resource: "user", resourceName: GRAFANA_USERNAME});
    grafanaFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["iam:CreateAccessKey", "iam:DeleteAccessKey"],
      resources: [userArn],
    }));
    grafanaFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["ssm:GetParameter", "ssm:PutParameter"],
      resources: [parameterArn(GRAFANA_PARAMETER_NAME)],
    }));
    grafanaFn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["secretsmanager:GetSecretValue"],
      resources: [legacySecretArns[1]],
    }));
    const grafanaProvider = new cr.Provider(this, "GrafanaProvider", {
      onEventHandler: grafanaFn,
      logGroup: new logs.LogGroup(this, "GrafanaProviderLogs", {
        retention: logs.RetentionDays.ONE_WEEK, removalPolicy: RemovalPolicy.DESTROY,
      }),
    });
    const grafanaKey = new CustomResource(this, "GrafanaCredential", {
      serviceToken: grafanaProvider.serviceToken,
      resourceType: "Custom::PantherGrafanaKey",
      properties: {UserName: GRAFANA_USERNAME, ParameterName: GRAFANA_PARAMETER_NAME},
    });
    grafanaKey.node.addDependency(grafanaUser);
    grafanaKey.applyRemovalPolicy(RemovalPolicy.RETAIN);

    const watchdog = iam.Role.fromRoleArn(this, "WatchdogRole", stack.formatArn({
      service: "iam", region: "", resource: "role", resourceName: "PantherWatchdogReadOnly",
    }), {mutable: true});
    watchdog.addToPrincipalPolicy(new iam.PolicyStatement({
      actions: ["ssm:GetParameter"],
      resources: [VIEWER_PARAMETER_NAME, GRAFANA_PARAMETER_NAME].map(parameterArn),
    }));
  }
}
