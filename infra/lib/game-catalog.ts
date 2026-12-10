import {AssetArchive} from "./asset-archive";
import * as path from "node:path";
import { Duration, RemovalPolicy } from "aws-cdk-lib";
import { Construct } from "constructs";
import * as api from "aws-cdk-lib/aws-apigatewayv2";
import * as integrations from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import { CharacterAppearances } from "./character-appearances";
import { PYTHON_RUNTIME } from "./lambda-runtimes";

export class GameCatalog extends Construct {
  readonly table: dynamodb.Table;
  constructor(scope: Construct, id: string, props: {
    bucket: s3.IBucket; api: api.HttpApi; authorizer: api.IHttpRouteAuthorizer; accessEnvironment: Record<string, string>; browseTable: dynamodb.ITable;
  }) {
    super(scope, id);
    const table = this.table = new dynamodb.Table(this, "Data", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      sortKey: { name: "sk", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      encryption: dynamodb.TableEncryption.DEFAULT,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    const fn = new lambda.Function(this, "Api", {
      runtime: PYTHON_RUNTIME, architecture: lambda.Architecture.ARM_64,
      handler: "catalog.handler", memorySize: 256, timeout: Duration.seconds(30),
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/media-api"), {
        exclude: ["**/__pycache__/**", "**/*.pyc"],
      }),
      logGroup: new logs.LogGroup(this, "Logs", { retention: logs.RetentionDays.ONE_WEEK }),
      environment: { ASSET_BUCKET_NAME: props.bucket.bucketName,
        CATALOG_TABLE: table.tableName, CATALOG_EDITORS: props.accessEnvironment.MODEL_PUBLISHERS,
        CATALOG_READERS: props.accessEnvironment.CATALOG_READERS,
        ASSET_MIGRATORS: props.accessEnvironment.ASSET_MIGRATORS },
    });
    AssetArchive.grantReferenceWrites(fn,props.browseTable);
    fn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:ConditionCheckItem"],
      resources: [table.tableArn],
    }));
    fn.addToRolePolicy(new iam.PolicyStatement({
      actions: ["dynamodb:UpdateItem"], resources: [table.tableArn],
      conditions: { "ForAllValues:StringEquals": { "dynamodb:LeadingKeys": ["GAMES"] } },
    }));
    CharacterAppearances.grantProducer(fn, props.browseTable, table);
    fn.addToRolePolicy(new iam.PolicyStatement({ actions: ["s3:ListBucket", "s3:ListBucketVersions"],
      resources: [props.bucket.bucketArn] }));
    fn.addToRolePolicy(new iam.PolicyStatement({ actions: ["s3:GetObject"],
      resources: [props.bucket.arnForObjects("games/*/content/*"), props.bucket.arnForObjects("games/*/catalog/assets/*"),
        props.bucket.arnForObjects("games/*/characters/*/profile.json")] }));
    const integration = new integrations.HttpLambdaIntegration("CatalogIntegration", fn);
    for (const route of ["/dashboard-recent", "/games", "/game", "/players", "/characters", "/character-details", "/character-details/history", "/character-details/inventory", "/character-details/verify"]) {
      props.api.addRoutes({ path: route, methods: [api.HttpMethod.GET], integration, authorizer: props.authorizer });
    }
    props.api.addRoutes({ path: "/games", methods: [api.HttpMethod.POST], integration, authorizer: props.authorizer });
    props.api.addRoutes({ path: "/game/ruleset", methods: [api.HttpMethod.POST], integration, authorizer: props.authorizer });
    props.api.addRoutes({ path: "/game/style", methods: [api.HttpMethod.POST], integration, authorizer: props.authorizer });
    props.api.addRoutes({ path: "/game/settings", methods: [api.HttpMethod.POST], integration, authorizer: props.authorizer });
    props.api.addRoutes({ path: "/character-profile", methods: [api.HttpMethod.POST], integration, authorizer: props.authorizer });
    props.api.addRoutes({ path: "/game/characters", methods: [api.HttpMethod.POST], integration, authorizer: props.authorizer });
    for(const route of ["/character-details","/character-details/migrate"]) {
      props.api.addRoutes({path:route,methods:[api.HttpMethod.POST],integration,authorizer:props.authorizer});
    }
  }
}
