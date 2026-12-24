import {AssetArchive} from "./asset-archive";
import * as fs from "node:fs";
import { webRelease } from "./web-release";
import * as path from "node:path";
import {
  Aspects,
  CfnOutput,
  CustomResource,
  Duration,
  Fn,
  RemovalPolicy,
  Stack,
  StackProps,
  Tags,
} from "aws-cdk-lib";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import * as apigwv2Authorizers from "aws-cdk-lib/aws-apigatewayv2-authorizers";
import * as apigwv2Integrations from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as cloudfront from "aws-cdk-lib/aws-cloudfront";
import * as origins from "aws-cdk-lib/aws-cloudfront-origins";
import * as acm from "aws-cdk-lib/aws-certificatemanager";
import * as cognito from "aws-cdk-lib/aws-cognito";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as s3deploy from "aws-cdk-lib/aws-s3-deployment";
import * as ssm from "aws-cdk-lib/aws-ssm";
import * as route53 from "aws-cdk-lib/aws-route53";
import { LiveRecordings } from "./live-recordings";
import { AssetBrowseIndex } from "./asset-browse-index";
import * as route53Targets from "aws-cdk-lib/aws-route53-targets";
import * as cr from "aws-cdk-lib/custom-resources";
import { Construct, IConstruct } from "constructs";
import { ModelProcessing } from "./model-processing";
import { GameCatalog } from "./game-catalog";
import { TVLibrary } from "./tv-library";
import { TranscriptSummaries } from "./transcript-summaries";
import { AssetGeneration } from "./asset-generation";
import { VideoScenes } from "./video-scenes";
import { CharacterAppearances } from "./character-appearances";
import { EditorialProcessing } from "./editorial-processing";
import { PlaybackProcessing } from "./playback-processing";
import { BrowserRecordings } from "./browser-recordings";
import { WorkflowWorkshop } from "./workflow-workshop";
import { PipelineWatch } from "./pipeline-watch";

import { DeploymentIdentities, validateIdentities } from "./deployment-identities";
import { catalogReaders, GRAFANA_PARAMETER_NAME, ReadOnlyAccess, recordingStarters, VIEWER_PARAMETER_NAME } from "./read-only-access";
import { PYTHON_RUNTIME } from "./lambda-runtimes";

// The module build has bare Three.js imports; static hosting needs this
// self-contained browser distribution instead.
export const MODEL_VIEWER_BUNDLE_PATH = path.join(
  __dirname,
  "../../node_modules/@google/model-viewer/dist/model-viewer.min.js",
);

export interface PantherMediaExplorerStackProps extends StackProps {
  readonly identities: DeploymentIdentities;
  readonly certificateArn: string;
  /** Referenced only to keep its cross-region export alive for one release. */
  readonly legacyCertificateArn: string;
  readonly cognitoDomainPrefix: string;
  readonly domainName: string;
  /** Served by the same distribution only so it can redirect to domainName. */
  readonly legacyDomainName: string;
  /** Route 53 zone of the legacy domain. The primary domain's DNS is external. */
  readonly hostedZoneId: string;
}

export class PantherMediaExplorerStack extends Stack {
  /** Read by PantherStallAlerts to find orphaned records and offline workers. */
  readonly pipelineTables: { editorial: dynamodb.ITable; model: dynamodb.ITable; playback: dynamodb.ITable; workshop: dynamodb.ITable };

  constructor(scope: Construct, id: string, props: PantherMediaExplorerStackProps) {
    super(scope, id, props);
    const identities = validateIdentities(props.identities);
    // The two-deployment migration is complete. Never re-enable password copies.
    if (this.node.tryGetContext("credentialCutover") !== undefined) {
      throw new Error("credentialCutover was retired; credential policy version 2 is unconditional");
    }
    const accessEnvironment = {
      CATALOG_READERS: catalogReaders(identities.users, identities).join(","),
      MODEL_PUBLISHERS: identities.publishers.join(","),
      MODEL_WORKERS: identities.workers.join(","),
      ASSET_MIGRATORS: identities.migrationAdmins.join(","),
      RECORDING_STARTERS: recordingStarters(identities).join(","),
    };

    if (this.node.tryGetContext("assetStorageMode") !== undefined) {
      throw new Error("assetStorageMode was retired; indexed layout version 2 is unconditional");
    }

    const certificate = acm.Certificate.fromCertificateArn(
      this,
      "DomainCertificate",
      props.certificateArn,
    );
    const hostedZone = route53.HostedZone.fromHostedZoneAttributes(this, "HostedZone", {
      hostedZoneId: props.hostedZoneId,
      zoneName: props.legacyDomainName,
    });

    Tags.of(this).add("Project", "Panther");
    Tags.of(this).add("ManagedBy", "AWS-CDK");
    Tags.of(this).add("Environment", "production");

    // Every table here (including the nested notification stack's) holds retained application
    // data. Deletion protection is free and updates in place; it also makes CloudFormation
    // refuse a replacement or removal instead of silently dropping a table.
    Aspects.of(this).add({
      visit(node: IConstruct) {
        if (node instanceof dynamodb.CfnTable) node.deletionProtectionEnabled = true;
      },
    });

    const privateAssetBucketName = ssm.StringParameter.valueForStringParameter(
      this,
      "/panther/foundation/private-asset-bucket",
    );
    const privateAssets = s3.Bucket.fromBucketName(
      this,
      "PrivateAssets",
      privateAssetBucketName,
    );

    const siteBucket = new s3.Bucket(this, "SiteBucket", {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    const responseHeadersPolicy = new cloudfront.ResponseHeadersPolicy(
      this,
      "ResponseHeadersPolicy",
      {
        responseHeadersPolicyName: "panther-media-explorer-security",
        securityHeadersBehavior: {
          contentSecurityPolicy: {
            contentSecurityPolicy: [
              "default-src 'self'",
              "base-uri 'self'",
              // GLB embedded images become blob URLs: ImageBitmapLoader fetches
              // them, while its HTMLImageElement fallback uses img-src. Permit
              // local blobs in these two directives, never executable scripts.
              "connect-src 'self' blob: https://*.amazonaws.com https://*.amazoncognito.com wss://api.openai.com",
              "frame-ancestors 'none'",
              "frame-src https://*.amazonaws.com",
              "img-src 'self' data: blob: https://*.amazonaws.com",
              "media-src 'self' blob: https://*.amazonaws.com",
              "object-src 'none'",
              // Model-viewer's bundled decoder initializes WebAssembly; this
              // permits WASM without enabling JavaScript eval.
              "script-src 'self' 'wasm-unsafe-eval'",
              // Exact hash of model-viewer 4.3.1's injected style element.
              "style-src 'self' 'sha256-F7kvx28zBT3UUQL/hTOYst+55RSmqyCY3muSCYmt6A4='",
              // Radix's portalled Select injects scrollbar-dependent scroll-lock
              // styles. Permit those style elements without relaxing scripts or
              // style attributes; their runtime bytes cannot use a fixed hash.
              "style-src-elem 'self' 'unsafe-inline'",
              "worker-src 'self' blob:",
            ].join("; "),
            override: true,
          },
          contentTypeOptions: { override: true },
          frameOptions: {
            frameOption: cloudfront.HeadersFrameOption.DENY,
            override: true,
          },
          referrerPolicy: {
            referrerPolicy: cloudfront.HeadersReferrerPolicy.NO_REFERRER,
            override: true,
          },
          strictTransportSecurity: {
            accessControlMaxAge: Duration.days(365),
            includeSubdomains: true,
            override: true,
          },
        },
        customHeadersBehavior: {
          customHeaders: [
            {
              header: "Permissions-Policy",
              value: "camera=(), geolocation=(), microphone=(self)",
              override: true,
            },
          ],
        },
      },
    );

    const distribution = new cloudfront.Distribution(this, "Distribution", {
      certificate,
      defaultBehavior: {
        origin: origins.S3BucketOrigin.withOriginAccessControl(siteBucket),
        cachePolicy: new cloudfront.CachePolicy(this, "SiteCachePolicy", {
          minTtl: Duration.seconds(0),
          defaultTtl: Duration.days(1),
          maxTtl: Duration.days(365),
          enableAcceptEncodingGzip: true,
          enableAcceptEncodingBrotli: true,
        }),
        viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
        responseHeadersPolicy,
      },
      defaultRootObject: "index.html",
      errorResponses: [
        {
          httpStatus: 403,
          responseHttpStatus: 200,
          responsePagePath: "/index.html",
          ttl: Duration.minutes(1),
        },
        {
          httpStatus: 404,
          responseHttpStatus: 200,
          responsePagePath: "/index.html",
          ttl: Duration.minutes(1),
        },
      ],
      domainNames: [props.domainName, props.legacyDomainName],
      // TLS 1.3 only. CloudFront offers hybrid post-quantum key exchange only on TLS 1.3, so this
      // also refuses TLS 1.2 clients (older than roughly Android 10 / iOS 12.2 / 2018 browsers).
      minimumProtocolVersion: cloudfront.SecurityPolicyProtocol.TLS_V1_3_2025,
      priceClass: cloudfront.PriceClass.PRICE_CLASS_100,
    });
    const siteUrl = `https://${props.domainName}`;
    const legacySiteUrl = `https://${props.legacyDomainName}`;

    const distributionAlias = route53.RecordTarget.fromAlias(
      new route53Targets.CloudFrontTarget(distribution),
    );
    new route53.ARecord(this, "IPv4Alias", {
      zone: hostedZone,
      recordName: props.legacyDomainName,
      target: distributionAlias,
    });
    new route53.AaaaRecord(this, "IPv6Alias", {
      zone: hostedZone,
      recordName: props.legacyDomainName,
      target: distributionAlias,
    });

    const userPool = new cognito.UserPool(this, "UserPool", {
      userPoolName: "panther-media-explorer",
      selfSignUpEnabled: false,
      signInAliases: { username: true, email: false },
      accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
      autoVerify: { email: true },
      keepOriginal: { email: true },
      mfa: cognito.Mfa.OPTIONAL,
      mfaSecondFactor: { otp: true, sms: false },
      passwordPolicy: {
        minLength: 16,
        requireDigits: true,
        requireLowercase: true,
        requireSymbols: true,
        requireUppercase: true,
        tempPasswordValidity: Duration.days(7),
      },
      // Free, updates in place, and blocks DeleteUserPool until it is switched off.
      deletionProtection: true,
      removalPolicy: RemovalPolicy.RETAIN,
    });

    const userPoolDomain = userPool.addDomain("Domain", {
      cognitoDomain: {
        domainPrefix: props.cognitoDomainPrefix,
      },
    });

    const userPoolClient = userPool.addClient("WebClient", {
      userPoolClientName: "panther-media-explorer-web",
      writeAttributes: new cognito.ClientAttributes().withStandardAttributes({fullname:true, email:true, profilePicture:true}),
      generateSecret: false,
      authFlows: { userSrp: true },
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
      authSessionValidity: Duration.minutes(3),
      accessTokenValidity: Duration.hours(24),
      idTokenValidity: Duration.hours(24),
      refreshTokenValidity: Duration.days(3650),
      oAuth: {
        flows: { authorizationCodeGrant: true },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.PROFILE, cognito.OAuthScope.EMAIL, cognito.OAuthScope.COGNITO_ADMIN],
        // The legacy URLs stay until the domain cutover is verified.
        callbackUrls: [`${siteUrl}/`, `${legacySiteUrl}/`],
        logoutUrls: [`${siteUrl}/`, `${legacySiteUrl}/`],
      },
    });
    // Explicitly disable refresh-token rotation so multi-tab requests, dropped
    // responses, or mobile sleep never invalidate the 10-year refresh token.
    (userPoolClient.node.defaultChild as cognito.CfnUserPoolClient).addPropertyOverride(
      "RefreshTokenRotation",
      { Feature: "DISABLED" },
    );

    const mediaApiLogGroup = new logs.LogGroup(this, "MediaApiLogGroup", {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const cliClient = userPool.addClient("CliClient", {
      userPoolClientName: "panther-cli",
      writeAttributes: new cognito.ClientAttributes().withStandardAttributes({fullname:true, email:true, profilePicture:true}),
      generateSecret: false,
      disableOAuth: true,
      authFlows: { userPassword: true },
      preventUserExistenceErrors: true,
      enableTokenRevocation: true,
      accessTokenValidity: Duration.hours(24),
      idTokenValidity: Duration.hours(24),
      refreshTokenValidity: Duration.days(3650),
    });
    (cliClient.node.defaultChild as cognito.CfnUserPoolClient).addPropertyOverride(
      "RefreshTokenRotation",
      { Feature: "DISABLED" },
    );
    const mediaApiFunction = new lambda.Function(this, "MediaApiFunction", {
      runtime: PYTHON_RUNTIME,
      architecture: lambda.Architecture.ARM_64,
      handler: "index.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/media-api"), {
        exclude: ["**/__pycache__/**", "**/*.pyc"],
      }),
      timeout: Duration.seconds(10),
      memorySize: 256,
      logGroup: mediaApiLogGroup,
      environment: {
        ASSET_BUCKET_NAME: privateAssets.bucketName,
        SIGNED_URL_TTL_SECONDS: "300",
        CATALOG_READERS: accessEnvironment.CATALOG_READERS,
        MODEL_PUBLISHERS: accessEnvironment.MODEL_PUBLISHERS,
      },
    });
    mediaApiFunction.addToRolePolicy(
      new iam.PolicyStatement({
        actions: ["s3:ListBucket"],
        resources: [privateAssets.bucketArn],
        conditions: {
          StringLike: {
            "s3:prefix": ["games", "games/*"],
          },
        },
      }),
    );
    mediaApiFunction.addToRolePolicy(
      new iam.PolicyStatement({
        actions: ["s3:GetObject"],
        resources: [privateAssets.arnForObjects("games/*")],
      }),
    );
    mediaApiFunction.addToRolePolicy(new iam.PolicyStatement({
      actions: ["s3:GetObjectVersion"],
      resources: [privateAssets.arnForObjects("games/*/content/*")],
    }));
    mediaApiFunction.addToRolePolicy(
      new iam.PolicyStatement({
        actions: ["s3:PutObject"],
        resources: ["games/*/content/*", "games/*/catalog/assets/*"].map(p => privateAssets.arnForObjects(p)),
        conditions: { StringEquals: { "s3:if-none-match": "*" } },
      }),
    );
    const authorizer = new apigwv2Authorizers.HttpJwtAuthorizer(
      "CognitoAuthorizer",
      `https://cognito-idp.${this.region}.${this.urlSuffix}/${userPool.userPoolId}`,
      {
        jwtAudience: [userPoolClient.userPoolClientId, cliClient.userPoolClientId],
      },
    );
    const mediaApi = new apigwv2.HttpApi(this, "MediaApi", {
      apiName: "panther-media-explorer",
      corsPreflight: {
        allowHeaders: ["authorization", "content-type"],
        allowMethods: [apigwv2.CorsHttpMethod.GET, apigwv2.CorsHttpMethod.POST],
        allowOrigins: [siteUrl],
        maxAge: Duration.days(1),
      },
    });
    const mediaIntegration = new apigwv2Integrations.HttpLambdaIntegration(
      "MediaIntegration",
      mediaApiFunction,
    );
    const assetBrowse = new AssetBrowseIndex(this, "AssetBrowseIndex", { bucket: privateAssets, api: mediaApi,
      authorizer, reader: mediaApiFunction, migrators: accessEnvironment.ASSET_MIGRATORS });
    const shares = new dynamodb.Table(this, "AssetShares", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    for (const publicAccess of [false, true]) {
      const name = publicAccess ? "PublicAssetShares" : "ManageAssetShares";
      const fn = new lambda.Function(this, name, {
        runtime: PYTHON_RUNTIME, architecture: lambda.Architecture.ARM_64,
        handler: `asset_shares.${publicAccess ? "public" : "manage"}`,
        code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/media-api"), {
          exclude: ["**/__pycache__/**", "**/*.pyc"],
        }),
        timeout: Duration.seconds(10), memorySize: 128,
        logGroup: new logs.LogGroup(this, `${name}Logs`, {
          retention: logs.RetentionDays.ONE_WEEK, removalPolicy: RemovalPolicy.DESTROY,
        }),
        environment: { ASSET_BUCKET_NAME: privateAssets.bucketName,
          ASSET_SHARES_TABLE: shares.tableName, SITE_ORIGIN: siteUrl,
          ...(publicAccess ? {} : { MODEL_PUBLISHERS: accessEnvironment.MODEL_PUBLISHERS }) },
      });
      shares.grant(fn, "dynamodb:GetItem", ...(publicAccess ? [] : ["dynamodb:PutItem", "dynamodb:UpdateItem"]));
      fn.addToRolePolicy(new iam.PolicyStatement({
        actions: publicAccess ? ["s3:GetObjectVersion"] : ["s3:GetObject"],
        resources: [privateAssets.arnForObjects("games/*/content/*"),
          ...(publicAccess ? [] : [privateAssets.arnForObjects("games/*/catalog/assets/*")])],
      }));
      const integration = new apigwv2Integrations.HttpLambdaIntegration(`${name}Integration`, fn);
      for (const route of publicAccess ? ["/s/{token}", "/s/{token}/watch", "/s/{token}/download", "/s/{token}/preview"] : ["/asset-shares", "/asset-shares/revoke", "/asset-shares/preview"]) {
        mediaApi.addRoutes({ path: route,
          methods: [publicAccess ? apigwv2.HttpMethod.GET : apigwv2.HttpMethod.POST],
          integration, ...(publicAccess ? {} : { authorizer }) });
      }
    }
    distribution.addBehavior("/s/*", new origins.HttpOrigin(Fn.select(2, Fn.split("/", mediaApi.apiEndpoint))), {
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD,
      cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
      originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
      responseHeadersPolicy,
    });
    const migrationLogs = new logs.LogGroup(this, "AssetMigrationLogs", {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const migrationLock = new dynamodb.Table(this, "AssetMigrationLock", {
      partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      removalPolicy: RemovalPolicy.RETAIN,
    });
    const migrations = new lambda.Function(this, "AssetMigrations", {
      runtime: PYTHON_RUNTIME,
      architecture: lambda.Architecture.ARM_64,
      handler: "asset_migrations.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/media-api"), {
        exclude: ["**/__pycache__/**", "**/*.pyc"],
      }),
      timeout: Duration.seconds(25), memorySize: 256,
      logGroup: migrationLogs,
      environment: { ASSET_BUCKET_NAME: privateAssets.bucketName,
        MIGRATION_LOCK_TABLE: migrationLock.tableName, ASSET_MIGRATORS: accessEnvironment.ASSET_MIGRATORS },
    });
    migrationLock.grant(migrations, "dynamodb:PutItem", "dynamodb:DeleteItem");
    migrations.addToRolePolicy(new iam.PolicyStatement({
      actions: ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectVersionTagging"],
      resources: [privateAssets.arnForObjects("games/*")],
    }));
    migrations.addToRolePolicy(new iam.PolicyStatement({
      actions: ["s3:PutObject", "s3:PutObjectTagging"],
      resources: [privateAssets.arnForObjects("games/*/content/*")],
      conditions: {
        StringLike: { "s3:x-amz-copy-source": [
          `${privateAssets.bucketName}/games/*/content/*`,
        ] },
        StringEquals: { "s3:x-amz-metadata-directive": "REPLACE" },
      },
    }));
    mediaApi.addRoutes({ path: "/asset-migrations", methods: [apigwv2.HttpMethod.POST],
      integration: new apigwv2Integrations.HttpLambdaIntegration("AssetMigrationsIntegration", migrations), authorizer });
    migrations.addToRolePolicy(new iam.PolicyStatement({
      // HEAD/GetObject on an absent destination needs bucket-level ListBucket to return
      // 404 instead of 403. A prefix condition cannot match a HEAD request.
      actions: ["s3:ListBucket"], resources: [privateAssets.bucketArn],
    }));
    // One-off indexed relocation. Absent by default; remove the reviewed plan context
    // and redeploy after all-game verification/retirement to remove every extra privilege.
    const relocationPlanFile = this.node.tryGetContext("assetRelocationPlan");
    if (relocationPlanFile !== undefined) {
      const ids: unknown = JSON.parse(fs.readFileSync(relocationPlanFile, "utf8"));
      if (!Array.isArray(ids) || ids.length < 1 || ids.length > 20 ||
          new Set(ids).size !== ids.length || !ids.every(id => typeof id === "string" && /^[a-f0-9]{64}$/.test(id))) {
        throw new Error("assetRelocationPlan requires 1–20 unique reviewed request SHA-256 hashes");
      }
      const relocation = new lambda.Function(this, "AssetRelocationV1", {
        runtime: PYTHON_RUNTIME, architecture: lambda.Architecture.ARM_64,
        handler: "asset_relocation.handler",
        code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/media-api"), {
          exclude: ["**/__pycache__/**", "**/*.pyc"],
        }), timeout: Duration.seconds(25), memorySize: 256, logGroup: migrationLogs,
        environment: {ASSET_BUCKET_NAME: privateAssets.bucketName, MIGRATION_LOCK_TABLE: migrationLock.tableName,
          ASSET_MIGRATORS: accessEnvironment.ASSET_MIGRATORS, ASSET_RELOCATION_IDS: JSON.stringify(ids)},
      });
      migrationLock.grant(relocation, "dynamodb:PutItem", "dynamodb:DeleteItem");
      relocation.addToRolePolicy(new iam.PolicyStatement({
        actions: ["s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectTagging", "s3:GetObjectVersionTagging"],
        resources: [privateAssets.arnForObjects("games/*")],
      }));
      relocation.addToRolePolicy(new iam.PolicyStatement({actions: ["s3:PutObject", "s3:PutObjectTagging"],
        resources: [privateAssets.arnForObjects("games/*/content/*")], conditions: {
          StringLike: {"s3:x-amz-copy-source": [`${privateAssets.bucketName}/games/*/content/*`]},
          StringEquals: {"s3:x-amz-metadata-directive": "REPLACE"},
          Null: {"s3:if-none-match": "false"},
        }}));
      relocation.addToRolePolicy(new iam.PolicyStatement({actions: ["s3:PutObject"],
        resources: [privateAssets.arnForObjects("games/*/catalog/assets/*")],
        conditions: {Null: {"s3:if-match": "false"}},
      }));
      relocation.addToRolePolicy(new iam.PolicyStatement({actions: ["s3:DeleteObject"],
        resources: [privateAssets.arnForObjects("games/*/content/*")],
        conditions: {Null: {"s3:if-match": "false"}},
      }));
      relocation.addToRolePolicy(new iam.PolicyStatement({actions: ["s3:ListBucket"], resources: [privateAssets.bucketArn]}));
      mediaApi.addRoutes({path: "/asset-relocations-v1", methods: [apigwv2.HttpMethod.POST], authorizer,
        integration: new apigwv2Integrations.HttpLambdaIntegration("AssetRelocationV1Integration", relocation)});
    }
    const gameCatalog = new GameCatalog(this, "GameCatalog", { bucket: privateAssets, api: mediaApi, authorizer, accessEnvironment, browseTable:assetBrowse.table });
    CharacterAppearances.grantProducer(mediaApiFunction,assetBrowse.table,gameCatalog.table);
    const workshop = new WorkflowWorkshop(this,"WorkflowWorkshop",{api:mediaApi,authorizer});
    const notifications = workshop.notifications;
    const modeling = new ModelProcessing(this, "ModelProcessing", { bucket: privateAssets, api: mediaApi, authorizer, accessEnvironment,browseTable:assetBrowse.table,catalogTable:gameCatalog.table, executionLogs: notifications.executionLogs });
    new CharacterAppearances(this,"CharacterAppearances",{bucket:privateAssets,api:mediaApi,authorizer,
      browseTable:assetBrowse.table,catalogTable:gameCatalog.table,accessEnvironment});
    new TVLibrary(this,"TVLibrary",{bucket:privateAssets,api:mediaApi,authorizer,browseTable:assetBrowse.table,
      catalogTable:gameCatalog.table,publishers:accessEnvironment.MODEL_PUBLISHERS});
    new VideoScenes(this,"VideoScenes",{bucket:privateAssets,api:mediaApi,authorizer,browseTable:assetBrowse.table,
      catalogTable:gameCatalog.table,accessEnvironment});
    new TranscriptSummaries(this,"TranscriptSummaries",{bucket:privateAssets,api:mediaApi,authorizer,catalogTable:gameCatalog.table,accessEnvironment});
    const assetGeneration = new AssetGeneration(this,"AssetGeneration",{bucket:privateAssets,api:mediaApi,authorizer,catalogTable:gameCatalog.table,browseTable:assetBrowse.table,accessEnvironment});
    const editorial = new EditorialProcessing(this, "EditorialProcessing", { bucket: privateAssets, api: mediaApi, authorizer, accessEnvironment, browseTable: assetBrowse.table, catalogTable: gameCatalog.table, executionLogs: notifications.executionLogs });
    new AssetArchive(this,"AssetArchive",{bucket:privateAssets,api:mediaApi,authorizer,browseTable:assetBrowse.table,catalogTable:gameCatalog.table,jobTables:[modeling.table,editorial.table,assetGeneration.table],accessEnvironment,apiLogs:notifications.archiveApiLogs,maintenanceLogs:notifications.archiveMaintenanceLogs});
    const playback = new PlaybackProcessing(this, "PlaybackProcessing", { bucket: privateAssets, api: mediaApi, authorizer, accessEnvironment, executionLogs: notifications.executionLogs });
    const browserRecording = new BrowserRecordings(this, "BrowserRecordings", {bucket: privateAssets, api: mediaApi, authorizer, accessEnvironment, playbackTable: playback.table, secretArn: this.node.tryGetContext("browserTranscriptionSecretArn")});
    workshop.bind({accessEnvironment,browseTable:assetBrowse.table,tables:{editorial:editorial.table,model:modeling.table,playback:playback.table,transcription:browserRecording.table},publicSiteUrl:`https://${props.domainName}`});
    this.pipelineTables = { editorial: editorial.table, model: modeling.table, playback: playback.table, workshop: workshop.index };
    new PipelineWatch(notifications, "PipelineWatch", {
      api: mediaApi,
      authorizer,
      workshopTable: workshop.index,
      jobs: {editorial: editorial.table, model: modeling.table, playback: playback.table},
      routes: [
        {id: "EditorialFail", path: "/editorial-jobs/fail", fn: editorial.broker},
        {id: "ModelFail", path: "/model-jobs/fail", fn: modeling.broker},
        {id: "WorkerHeartbeat", path: "/workflows/heartbeat", fn: workshop.reader},
      ],
    });
    new LiveRecordings(this, "LiveRecordings", { api: mediaApi, authorizer, accessEnvironment });
    for (const route of ["/objects", "/object-url", "/assets", "/asset-document", "/character", "/character-profile", "/character-versions"]) {
      mediaApi.addRoutes({
        path: route,
        methods: [apigwv2.HttpMethod.GET],
        integration: mediaIntegration,
        authorizer,
      });
    }
    mediaApi.addRoutes({ path: "/image-links", methods: [apigwv2.HttpMethod.POST],
      integration: mediaIntegration, authorizer });
    for (const path of ["/character-model", "/character-portrait"]) mediaApi.addRoutes({
      path,
      methods: [apigwv2.HttpMethod.PUT],
      integration: mediaIntegration,
      authorizer,
    });
    mediaApi.addRoutes({
      path: "/uploads",
      methods: [apigwv2.HttpMethod.POST],
      integration: mediaIntegration,
      authorizer,
    });

    // Remembered web sessions use a first-party HttpOnly cookie, not persistent
    // browser JavaScript storage. These public routes authenticate with the
    // refresh credential and reject requests from any other Origin.
    const webSessionLogs = new logs.LogGroup(this, "WebSessionLogGroup", {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const webSession = new lambda.Function(this, "WebSessionFunction", {
      runtime: PYTHON_RUNTIME,
      architecture: lambda.Architecture.ARM_64,
      handler: "index.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/web-session"), {
        exclude: ["**/__pycache__/**", "**/*.pyc"],
      }),
      timeout: Duration.seconds(30),
      memorySize: 128,
      logGroup: webSessionLogs,
      environment: {
        WEB_CLIENT_ID: userPoolClient.userPoolClientId,
        SITE_ORIGIN: siteUrl,
        COGNITO_DOMAIN: userPoolDomain.baseUrl(),
      },
    });
    const sessionIntegration = new apigwv2Integrations.HttpLambdaIntegration("WebSessionIntegration", webSession);
    for (const route of ["/auth/session", "/auth/refresh", "/auth/logout", "/auth/account", "/auth/recovery"]) {
      mediaApi.addRoutes({ path: route, methods: [apigwv2.HttpMethod.POST], integration: sessionIntegration });
    }
    distribution.addBehavior("/auth/*", new origins.HttpOrigin(Fn.select(2, Fn.split("/", mediaApi.apiEndpoint))), {
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
      cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
      originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
      responseHeadersPolicy,
    });

    const passwordParameterPrefix = "/panther/media-explorer/users";
    const provisionerLogGroup = new logs.LogGroup(this, "UserProvisionerLogGroup", {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const provisionerFunction = new lambda.Function(this, "UserProvisionerFunction", {
      runtime: PYTHON_RUNTIME,
      architecture: lambda.Architecture.ARM_64,
      handler: "index.handler",
      code: lambda.Code.fromAsset(path.join(__dirname, "../../lambda/user-provisioner")),
      timeout: Duration.seconds(30),
      memorySize: 128,
      logGroup: provisionerLogGroup,
    });
    provisionerFunction.addToRolePolicy(
      new iam.PolicyStatement({
        actions: [
          "cognito-idp:AdminCreateUser",
          "cognito-idp:AdminGetUser",
        ],
        resources: [userPool.userPoolArn],
      }),
    );
    provisionerFunction.addToRolePolicy(
      new iam.PolicyStatement({
        actions: ["ssm:DeleteParameter"],
        resources: [
          this.formatArn({
            service: "ssm",
            resource: "parameter",
            resourceName: "panther/media-explorer/users/*",
          }),
        ],
      }),
    );

    const providerLogGroup = new logs.LogGroup(this, "UserProviderLogGroup", {
      retention: logs.RetentionDays.ONE_WEEK,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const userProvider = new cr.Provider(this, "UserProvider", {
      onEventHandler: provisionerFunction,
      logGroup: providerLogGroup,
    });

    for (const username of identities.users) {
      const account = new CustomResource(this, `User-${username}`, {
        serviceToken: userProvider.serviceToken,
        resourceType: "Custom::PantherMediaUser",
        properties: {
          UserPoolId: userPool.userPoolId,
          Username: username,
          PasswordParameterName: `${passwordParameterPrefix}/${username}/password`,
          CredentialPolicyVersion: 2,
          ...(identities.invitationEmails?.[username] ? {InvitationEmail: identities.invitationEmails[username]} : {}),
          ...(identities.passwordBootstrap?.includes(username) ? {PasswordBootstrap: true} : {}),
        },
      });
      account.applyRemovalPolicy(RemovalPolicy.RETAIN);
      account.node.addDependency(provisionerFunction);
    }

    const siteDirectory = path.join(__dirname, "../../../web/media-explorer");
    const release = webRelease(
      fs.readFileSync(path.join(siteDirectory, "index.html"), "utf8")
        .replace("</head>", '<script src="/release.js" defer></script>\n  </head>'),
      Object.fromEntries([
        ...["app.js", "styles.css", "release.js", "pcm-capture-v1.js", "ui-runtime.js", "ui-system.css", "favicon.svg"].map(name =>
          [name, fs.readFileSync(path.join(siteDirectory, name), "utf8")]),
        ["vendor/model-viewer.min.js", fs.readFileSync(MODEL_VIEWER_BUNDLE_PATH, "utf8")],
      ]),
    );
    // Raster previews are UI assets, separate from immutable game/source storage.
    new s3deploy.BucketDeployment(this, "VisualStylePreviews", {
      destinationBucket: siteBucket,
      destinationKeyPrefix: "style-previews",
      sources: [s3deploy.Source.asset(path.join(siteDirectory, "style-previews"))],
      cacheControl: [s3deploy.CacheControl.fromString("public,max-age=3600")],
      distribution,
      distributionPaths: ["/style-previews/*"],
      prune: false,
    });
    const releaseFiles = new s3deploy.BucketDeployment(this, "VersionedSiteFiles", {
      destinationBucket: siteBucket,
      sources: Object.entries(release.files).map(([name, content]) => s3deploy.Source.data(name, content)),
      cacheControl: [s3deploy.CacheControl.fromString("public,max-age=31536000,immutable")],
      // Old documents and open tabs can still request their exact release's files.
      prune: false,
    });
    const siteDeployment = new s3deploy.BucketDeployment(this, "SiteDeployment", {
      destinationBucket: siteBucket,
      // Entry points must revalidate; publish only after immutable files exist.
      cacheControl: [s3deploy.CacheControl.noCache()],
      sources: [
        ...["panther", "moon", "star"].map(name => s3deploy.Source.data(`avatars/${name}.svg`,
          fs.readFileSync(path.join(siteDirectory, `avatars/${name}.svg`), "utf8"))),
        s3deploy.Source.data("index.html", release.html),
        s3deploy.Source.data("release.json", release.manifest),
        s3deploy.Source.data("cli-config.json", JSON.stringify({
          apiUrl: mediaApi.apiEndpoint,
          clientId: cliClient.userPoolClientId,
          region: this.region,
          maxUploadBytes: 1024 * 1024 * 1024,
        })),
        s3deploy.Source.data(
          "config.js",
          [
            "window.PANTHER_CONFIG = ",
            JSON.stringify({
              apiUrl: mediaApi.apiEndpoint,
              clientId: userPoolClient.userPoolClientId,
              cognitoDomain: userPoolDomain.baseUrl(),
              redirectUri: `${siteUrl}/`,
            }),
            ";\n",
          ].join(""),
        ),
      ],
      distribution,
      distributionPaths: ["/*"],
      prune: false,
    });
    siteDeployment.node.addDependency(releaseFiles);

    new CfnOutput(this, "LegacyCertificateArn", {
      value: props.legacyCertificateArn,
      description: "Previous certificate, referenced until its export can be removed",
    });
    new CfnOutput(this, "MediaExplorerUrl", {
      value: siteUrl,
      description: "Password-protected Panther media explorer",
    });
    // The parent stack is already at CloudFormation's 500-resource limit.
    new ReadOnlyAccess(notifications, "ReadOnlyAccess", {userPool});
    new CfnOutput(this, "ViewerCredentialsParameter", {
      value: VIEWER_PARAMETER_NAME,
      description: "SecureString parameter for the synthetic catalog reader. The value is not an output.",
    });
    new CfnOutput(this, "GrafanaCredentialsParameter", {
      value: GRAFANA_PARAMETER_NAME,
      description: "SecureString parameter for the Grafana CloudWatch key. The value is not an output.",
    });
    new CfnOutput(this, "UserPoolId", {
      value: userPool.userPoolId,
      description: "Cognito user pool for the media explorer",
    });
    new CfnOutput(this, "WebClientId", {
      value: userPoolClient.userPoolClientId,
      description: "Public OAuth client ID used by the media explorer",
    });
  }
}
