#!/usr/bin/env node

import * as cdk from "aws-cdk-lib";
import { PantherAccessStack } from "../lib/panther-access-stack";
import { PantherDomainStack } from "../lib/panther-domain-stack";
import { PantherFoundationStack } from "../lib/panther-foundation-stack";
import { PantherGitHubDeployStack } from "../lib/panther-github-deploy-stack";
import { PantherMediaExplorerStack } from "../lib/panther-media-explorer-stack";
import { PantherCostAnomaliesStack } from "../lib/panther-cost-anomalies-stack";
import { loadIdentities } from "../lib/deployment-identities";
import { loadMachineAccess, PantherMachineAccessStack } from "../lib/panther-machine-access-stack";
import { PantherWatchdogStack } from "../lib/panther-watchdog-stack";

const app = new cdk.App();

// Every stack holds retained or hard-to-recreate resources (data tables, the user pool, DNS,
// deploy and identity roles). Termination protection is free and applies without touching
// any resource; deleting a stack requires switching it off first.

const region =
  app.node.tryGetContext("region") ?? process.env.PANTHER_AWS_REGION ?? "us-west-2";
const account =
  app.node.tryGetContext("account") ?? process.env.PANTHER_AWS_ACCOUNT_ID;
const budgetEmail = app.node.tryGetContext("budgetEmail");
const administratorEmail = app.node.tryGetContext("administratorEmail");
const identityCenterInstanceArn = app.node.tryGetContext("identityCenterInstanceArn");
const identityStoreId = app.node.tryGetContext("identityStoreId");
const monthlyBudgetUsd = Number(app.node.tryGetContext("monthlyBudgetUsd") ?? 10);
const anomalyThresholdUsd = Number(app.node.tryGetContext("anomalyThresholdUsd") ?? 1);
function percentages(name: string): number[] | undefined {
  const value = app.node.tryGetContext(name);
  return value === undefined ? undefined : String(value).split(",").map(Number);
}
const domainName = app.node.tryGetContext("domainName") ?? "panther.fourmajor.com";
// The previous domain stays on the distribution and redirects until its registration lapses.
const legacyDomainName = app.node.tryGetContext("legacyDomainName") ?? "panther.place";
const mediaExplorerDomainPrefix =
  app.node.tryGetContext("mediaExplorerDomainPrefix") ?? "panther-media-fourmajor";

if (!account || !/^\d{12}$/.test(account)) {
  throw new Error("account CDK context must be the 12-digit Panther AWS account ID");
}

if (app.node.tryGetContext("machineAccess") === "true") {
  new PantherMachineAccessStack(app, "PantherMachineAccess", {
    env: { account, region },
    configuration: loadMachineAccess(process.env.PANTHER_MACHINE_ACCESS_FILE, account),
    terminationProtection: true,
    description: "Certificate-backed unattended laptop AWS administration",
  });
} else if (process.env.PANTHER_MACHINE_ACCESS_FILE) {
  throw new Error("Private machine configuration requires explicit --context machineAccess=true");
}

if (!Number.isFinite(monthlyBudgetUsd) || monthlyBudgetUsd <= 0) {
  throw new Error("monthlyBudgetUsd must be a positive number");
}

if (!/^[a-z0-9-]{1,63}$/.test(mediaExplorerDomainPrefix)) {
  throw new Error(
    "mediaExplorerDomainPrefix must contain 1-63 lowercase letters, numbers, or hyphens",
  );
}

if (domainName !== "panther.fourmajor.com") {
  throw new Error("domainName must be panther.fourmajor.com unless the architecture decision changes");
}
if (legacyDomainName !== "panther.place") {
  throw new Error("legacyDomainName must be panther.place until the legacy redirect is retired");
}

const domain = new PantherDomainStack(app, "PantherDomain", {
  env: {
    account,
    // CloudFront certificates must live in us-east-1, so domain resources are anchored there.
    region: "us-east-1",
  },
  crossRegionReferences: true,
  domainName,
  legacyDomainName,
  terminationProtection: true,
  description: "Public DNS and global certificate foundation for the Panther web application",
});

const costAnomalies = new PantherCostAnomaliesStack(app, "PantherCostAnomalies", {
  env: { account, region }, budgetEmail, anomalyThresholdUsd,
  terminationProtection: true,
  description: "Account-wide service cost anomaly monitoring and daily fallback alerts",
});

const foundation = new PantherFoundationStack(app, "PantherFoundation", {
  env: {
    account,
    region,
  },
  applicationOrigins: [`https://${domainName}`, `https://${legacyDomainName}`],
  budgetEmail,
  monthlyBudgetUsd,
  firstSpendUsd: Number(app.node.tryGetContext("firstSpendUsd") ?? 1),
  actualBudgetPercentages: percentages("actualBudgetPercentages"),
  forecastBudgetPercentages: percentages("forecastBudgetPercentages"),
  anomalyMonitorArn: costAnomalies.monitorArn,
  anomalyThresholdUsd,
  terminationProtection: true,
  description: "Near-zero-idle foundation for Panther application and game assets",
});

const mediaExplorer = new PantherMediaExplorerStack(app, "PantherMediaExplorer", {
  identities: loadIdentities(account, process.env.PANTHER_IDENTITIES_FILE),
  env: {
    account,
    region,
  },
  certificateArn: domain.certificate.certificateArn,
  legacyCertificateArn: domain.legacyCertificate.certificateArn,
  cognitoDomainPrefix: mediaExplorerDomainPrefix,
  crossRegionReferences: true,
  domainName,
  legacyDomainName,
  hostedZoneId: domain.hostedZone.hostedZoneId,
  terminationProtection: true,
  description: "Password-protected serverless browser for private Panther media",
});
mediaExplorer.addStackDependency(foundation);
mediaExplorer.addStackDependency(domain);

const accessContext = [
  administratorEmail,
  identityCenterInstanceArn,
  identityStoreId,
];
if (accessContext.some(Boolean) && !accessContext.every(Boolean)) {
  throw new Error(
    "administratorEmail, identityCenterInstanceArn, and identityStoreId must be provided together",
  );
}

new PantherWatchdogStack(app, "PantherWatchdog", {
  env: { account, region },
  terminationProtection: true,
  description: "Read-only IAM identity for unattended Panther pipeline watchdog checks",
});

const configuredProvider = app.node.tryGetContext("githubOidcProviderArn");
new PantherGitHubDeployStack(app, "PantherGitHubDeploy", {
  env: { account, region },
  repository: "fourmajor/panther",
  providerArn:
    typeof configuredProvider === "string" && configuredProvider.includes(":oidc-provider/")
      ? configuredProvider
      : undefined,
  terminationProtection: true,
  description: "GitHub Actions OIDC deploy role for fourmajor/panther main",
});

if (administratorEmail && identityCenterInstanceArn && identityStoreId) {
  new PantherAccessStack(app, "PantherAccess", {
    env: {
      account,
      region,
    },
    administratorEmail,
    identityCenterInstanceArn,
    identityStoreId,
    terminationProtection: true,
    description: "Short-lived administrative and asset-upload access for Panther",
  });
}
