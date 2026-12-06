import {
  CfnOutput,
  Duration,
  RemovalPolicy,
  Stack,
  StackProps,
  Tags,
} from "aws-cdk-lib";
import * as ce from "aws-cdk-lib/aws-ce";
import * as iam from "aws-cdk-lib/aws-iam";
import * as sns from "aws-cdk-lib/aws-sns";
import * as subscriptions from "aws-cdk-lib/aws-sns-subscriptions";
import * as organizations from "aws-cdk-lib/aws-organizations";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import { alertEmail, anomalyThreshold } from "./panther-cost-anomalies-stack";

export interface PantherFoundationStackProps extends StackProps {
  /** Browser origins allowed to read and upload private assets with signed requests. */
  readonly applicationOrigins: string[];
  readonly budgetEmail?: string;
  readonly anomalyMonitorArn?: string;
  readonly anomalyThresholdUsd?: number;
}

export class PantherFoundationStack extends Stack {
  constructor(scope: Construct, id: string, props: PantherFoundationStackProps) {
    super(scope, id, props);

    Tags.of(this).add("Project", "Panther");
    Tags.of(this).add("ManagedBy", "AWS-CDK");
    Tags.of(this).add("Environment", "production");

    const organization = new organizations.CfnOrganization(this, "Organization", {
      featureSet: "ALL",
    });
    organization.applyRemovalPolicy(RemovalPolicy.RETAIN);

    // Versioning on private originals is a 30-day recovery window, not an archive.
    const privateAssets = this.createAssetBucket(
      "PrivateAssets",
      props.applicationOrigins,
      Duration.days(30),
    );
    const publishedAssets = this.createAssetBucket("PublishedAssets");
    // Native CloudFormation configuration; no notification-management custom Lambda.
    (privateAssets.node.defaultChild as s3.CfnBucket).notificationConfiguration = {
      eventBridgeConfiguration: { eventBridgeEnabled: true },
    };

    new ssm.StringParameter(
      this,
      "PrivateAssetBucketParameter",
      {
        parameterName: "/panther/foundation/private-asset-bucket",
        description: "Bucket containing private Panther originals and working assets",
        stringValue: privateAssets.bucketName,
      },
    );

    new ssm.StringParameter(this, "PublishedAssetBucketParameter", {
      parameterName: "/panther/foundation/published-asset-bucket",
      description: "Bucket containing assets explicitly approved for publication",
      stringValue: publishedAssets.bucketName,
    });

    const email = alertEmail(this, props.budgetEmail);
    // Account budgets are owned by the organization stacks, not this one.
    if (props.anomalyMonitorArn) {
      const topic = new sns.Topic(this, "CostAlertTopic", {
        topicName: "panther-cost-alerts", displayName: "Panther cost alerts",
        enforceSSL: true,
      });
      const policy = topic.addToResourcePolicy(new iam.PolicyStatement({
        principals: [new iam.ServicePrincipal("costalerts.amazonaws.com")],
        actions: ["sns:Publish"], resources: [topic.topicArn],
        conditions: { StringEquals: { "aws:SourceAccount": this.account } },
      }));
      topic.addSubscription(new subscriptions.EmailSubscription(email));
      const immediate = new ce.CfnAnomalySubscription(this, "ImmediateAnomalySubscription", {
        subscriptionName: "panther-immediate-anomalies", frequency: "IMMEDIATE",
        monitorArnList: [props.anomalyMonitorArn],
        thresholdExpression: anomalyThreshold(props.anomalyThresholdUsd ?? 1),
        subscribers: [{ type: "SNS", address: topic.topicArn }],
      });
      if (policy.policyDependable) immediate.node.addDependency(policy.policyDependable);
      new CfnOutput(this, "CostAlertTopicArn", { value: topic.topicArn,
        description: "Confirm the email subscription, then use the cost-alert runbook to test delivery" });
    }

    new CfnOutput(this, "PrivateAssetBucketName", {
      value: privateAssets.bucketName,
      description: "Upload private game assets to this bucket",
    });

    new CfnOutput(this, "PublishedAssetBucketName", {
      value: publishedAssets.bucketName,
      description: "Future origin for deliberately published assets",
    });

    new CfnOutput(this, "AssetKeyPattern", {
      value: "games/<game-id>/assets/<asset-id>/original/<filename>",
      description: "Canonical key pattern for original assets",
    });
  }

  private createAssetBucket(id: string, applicationOrigins?: string[], expireNoncurrentAfter?: Duration): s3.Bucket {
    return new s3.Bucket(this, id, {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      versioned: true,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
      removalPolicy: RemovalPolicy.RETAIN,
      autoDeleteObjects: false,
      cors: applicationOrigins?.length
        ? [
            {
              allowedHeaders: ["*"],
              // Signed browser uploads (including retained room audio) require a PUT preflight.
              // CORS does not grant write access; the signed request and conditional-write policy do.
              allowedMethods: [s3.HttpMethods.GET, s3.HttpMethods.HEAD, s3.HttpMethods.PUT],
              allowedOrigins: applicationOrigins,
              exposedHeaders: ["ETag"],
              maxAge: Duration.hours(1).toSeconds(),
            },
          ]
        : undefined,
      lifecycleRules: [
        {
          id: "AbortIncompleteMultipartUploads",
          abortIncompleteMultipartUploadAfter: Duration.days(7),
        },
        ...(expireNoncurrentAfter ? [{
          id: "ExpireNoncurrentVersions",
          noncurrentVersionExpiration: expireNoncurrentAfter,
        }] : []),
      ],
    });
  }
}
