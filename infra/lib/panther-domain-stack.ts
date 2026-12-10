import { CfnOutput, RemovalPolicy, Stack, StackProps, Tags } from "aws-cdk-lib";
import * as acm from "aws-cdk-lib/aws-certificatemanager";
import * as route53 from "aws-cdk-lib/aws-route53";
import { Construct } from "constructs";

export interface PantherDomainStackProps extends StackProps {
  /** Primary application domain. Its DNS is hosted outside this account. */
  readonly domainName: string;
  /** Previous application domain, hosted in Route 53 here, kept only to redirect. */
  readonly legacyDomainName: string;
}

export class PantherDomainStack extends Stack {
  /** Covers the primary and legacy domains for the CloudFront distribution. */
  public readonly certificate: acm.Certificate;
  /** Legacy-only certificate, kept while the deployed distribution still references it. */
  public readonly legacyCertificate: acm.Certificate;
  public readonly hostedZone: route53.PublicHostedZone;

  constructor(scope: Construct, id: string, props: PantherDomainStackProps) {
    super(scope, id, props);

    Tags.of(this).add("Project", "Panther");
    Tags.of(this).add("ManagedBy", "AWS-CDK");
    Tags.of(this).add("Environment", "production");

    this.hostedZone = new route53.PublicHostedZone(this, "HostedZone", {
      zoneName: props.legacyDomainName,
      comment: "Public DNS for the Panther web application",
    });
    this.hostedZone.applyRemovalPolicy(RemovalPolicy.RETAIN);

    // Logical ID unchanged so the existing certificate and its cross-region export survive
    // until the distribution has moved to the new certificate. Remove in a later release.
    this.legacyCertificate = new acm.Certificate(this, "Certificate", {
      domainName: props.legacyDomainName,
      validation: acm.CertificateValidation.fromDns(this.hostedZone),
    });

    // The primary domain's validation record is created by hand in its external DNS
    // provider; CloudFormation waits until ACM sees it. The legacy name validates here.
    this.certificate = new acm.Certificate(this, "SiteCertificate", {
      domainName: props.domainName,
      subjectAlternativeNames: [props.legacyDomainName],
      validation: acm.CertificateValidation.fromDnsMultiZone({
        [props.legacyDomainName]: this.hostedZone,
      }),
    });

    new CfnOutput(this, "HostedZoneId", {
      value: this.hostedZone.hostedZoneId,
      description: "Route 53 public hosted zone for the legacy domain, managed by CDK",
    });
    new CfnOutput(this, "DomainName", {
      value: props.domainName,
      description: "Primary Panther application domain",
    });
    new CfnOutput(this, "LegacyDomainName", {
      value: props.legacyDomainName,
      description: "Previous Panther domain, redirected to the primary domain",
    });
    new CfnOutput(this, "CertificateArn", {
      value: this.certificate.certificateArn,
      description: "ACM certificate for the Panther CloudFront distribution",
    });
    new CfnOutput(this, "LegacyCertificateArn", {
      value: this.legacyCertificate.certificateArn,
      description: "Previous legacy-only ACM certificate, pending removal",
    });
  }
}
