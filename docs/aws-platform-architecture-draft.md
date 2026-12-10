# Panther AWS Platform Architecture

Status: Early draft

Operational update (2026-10-15): the manual-only CI descriptions below preserve the initial
baseline proposal, not current policy. Reviewed `main` now has owner-authorized nightly
self-hosted quality checks; arbitrary branch, PR and fork execution remains disabled.
See `continuous-quality.md` and `self-hosted-runner.md` for the current test/release process.

## Purpose

This document describes the initial cloud architecture for Panther. It focuses on establishing
low-cost AWS infrastructure for storing game assets now, while leaving a clear path to a private,
group-facing web application and on-demand transcript processing later.

Application code and infrastructure code are maintained in GitHub. Application data and game
assets live in a dedicated AWS account and are never stored in the application repository.

## Primary Requirements

- Use one dedicated AWS account for the Panther application and its game data.
- Treat GitHub as the source of truth for application and infrastructure code.
- Define infrastructure as code using AWS CDK.
- Use local laptop checks and deployments initially; automatic CI is not required for the baseline.
- Run manually triggered, trusted CI in a disposable Docker runner on the owner's MacBook.
- Move that runner to another owned computer later; automatic CI remains deferred.
- Support private group collaboration and selectively published web content.
- Support open-ended asset types without changing the S3 hierarchy for each new type.
- Preserve original recordings and generated artifacts independently of application deployments.
- Keep idle cost close to zero. Small ongoing charges for retained storage, DNS, and domain
  registration are acceptable.
- Avoid always-on infrastructure unless a later requirement clearly justifies it.

## Scope and Tenancy

The deployment supports one trusted gaming group and multiple games, including test games.
One application/domain provides a game selector and game-scoped URLs. A retained on-demand
DynamoDB catalog stores distinct Game, Player, Character, and GameMembership records. Actual
rosters remain private data, never CDK seed data or repository content. Player identities are
independent of login accounts; a DM is a membership role, not a fictional character.

Panther will not initially implement general-purpose multi-tenancy. In particular, it will not
provide tenant billing, tenant administration, per-tenant infrastructure, or adversarial tenant
isolation.

The data model and object paths should still carry a `game_id`. This is a low-cost precaution that
allows games to share the application without mixing their assets. This is not adversarial
multi-tenancy: both configured group accounts currently access all games.

## High-Level Architecture

```mermaid
flowchart LR
    Laptop[Developer laptop] -->|Test, build, and CDK deploy| IaC[CloudFormation stacks]
    GitHub[GitHub repository] -. Manual trusted checks .-> Runner[MacBook Docker runner]
    IaC --> AWS[AWS account]

    Group[Gaming group] --> Web[CloudFront / web application]
    Web --> API[API Gateway + Lambda]
    Web --> Published[Published assets in S3]
    API --> Data[DynamoDB]
    API --> Private[Private assets in S3]

    Private --> Queue[On-demand processing]
    Queue --> Transcript[Transcription and generation]
    Transcript --> Private
    Transcript --> Data
```

## AWS Services

### Asset storage

Amazon S3 is the durable source of truth for uploaded and generated files.

- A private asset bucket holds source documents, raw recordings, working transcripts, and other
  group-only material.
- A published asset bucket holds only explicitly approved web media and exports.
- Public access is blocked on the private bucket.
- Published content is served through CloudFront rather than directly exposing the bucket.
- Versioning and lifecycle policies protect important files while controlling long-term cost.
- Default S3 encryption is used initially. A customer-managed KMS key is not required for the first
  deployment.

Stable asset identities are separate from their physical storage paths. The implemented version-2
organization and required all-game migration are described in [asset-storage.md](asset-storage.md).
That runbook's rollout status is authoritative; merging code alone does not move production data.
An asset can have retained source files and any number of derived representations:

```text
games/<game-id>/content/characters/<character-id>/<collection>/<asset-id>/<filename>
games/<game-id>/content/sessions/<session-id>/<collection>/<asset-id>/<filename>
games/<game-id>/content/library/<collection>/<asset-id>/<filename>
games/<game-id>/catalog/assets/<asset-id>/<reference-namespace>/<filename>.json
games/<game-id>/characters/<character-id>/profile.json
```

The private bucket contains canonical originals and working derivatives. The published bucket uses
the same game and asset identifiers, but contains only representations deliberately approved for
web access.

Current asset metadata lives in S3 object metadata and structured artifacts; the location catalog is
also a small S3 JSON record. A general asset-metadata database is a possible future index, not a
currently deployed prerequisite. Structured game/job state uses on-demand DynamoDB separately.
Metadata includes `asset_id`, `game_id`, optional `session_id`, title, open-ended `asset_kind`, MIME
type, visibility, tags, relationships, provenance, checksum, and available representations.
`asset_kind` is a namespaced string rather than a closed enumeration, allowing new kinds to be
introduced without an infrastructure or schema migration.

Examples of assets and representations that fit this model:

| Asset | Possible original | Possible derived representations |
|---|---|---|
| Portrait | PNG, JPEG, or source project | WebP, thumbnail, cropped avatar |
| 3D character | glTF source plus provenance | Size-limited GLB and poster image |
| Generated video | Source video and generation metadata | Web MP4, poster image, captions |
| Transcript | Timestamped JSON | Markdown, HTML, subtitles, searchable text |
| Music | WAV, FLAC, or licensed source | Streaming format, preview, waveform |
| Map | Image, PDF, or native source | Web image, thumbnail, tiles |
| Game document | PDF or native document | Preview images, extracted text |
| Narrative story | Markdown or structured text | HTML, PDF, ebook, narrated audio |

This list is illustrative, not exhaustive. Collections, sessions, characters, locations, and other
domain concepts refer to asset IDs rather than relying on asset placement in type-specific folders.
Native or licensed game artifacts are private by default.

### Application data

DynamoDB on-demand is the default database choice for sessions, speakers, artifact metadata,
transcript state, and lightweight collaboration data. It has no provisioned database server and is
well suited to the near-zero-idle-cost requirement.

If relational querying becomes important, Aurora Serverless v2 PostgreSQL with automatic pause at
zero capacity is the preferred alternative. A conventional always-on RDS instance is not part of
the initial design.

### Web application and access

- CloudFront and a private S3 site bucket serve the initial group-facing media explorer.
- Cognito provides invited-user authentication with self-registration disabled.
- API Gateway and Lambda provide a read-only media API protected by a Cognito JWT authorizer.
- Private files are accessed through short-lived signed URLs.
- Published files are deliberately promoted to the published asset bucket.

The initial explorer can navigate the private `games/` hierarchy and preview files. It intentionally
does not upload, delete, rename, or publish assets. Those operations will first be introduced through
the Panther CLI and can later be added to the web application with explicit authorization rules.

Character profiles are private JSON manifests that refer to ordinary asset keys. The interactive
viewer requests a fresh short-lived URL only when a user chooses to load the model. A web GLB is
limited to 5 MB, loads progressively behind a poster image, and preserves links to its original glTF
and provenance manifest. Rendering happens in the user's browser, so no rendering service remains
running between visits.

Configured Cognito users are provisioned by a CDK custom resource using private deployment data.
Credential-policy version 2 preserves existing accounts/passwords, sends temporary Cognito email
invitations for new accounts and purges the previous retrievable SSM password copies. Cognito is
the sole password authority. The provisioner cannot set permanent passwords, delete accounts,
read secrets or write parameters. It runs only during stack lifecycle operations. See
[account management](account-management.md) for rollout verification and self-service controls.

### Processing

Transcription and media generation run only when work exists.

- S3 events and queues initiate processing.
- Step Functions may coordinate longer workflows.
- Lambda handles short orchestration and transformation steps.
- AWS-managed transcription or on-demand container tasks handle longer processing.
- No worker fleet remains running between sessions.

The exact transcription provider is intentionally left open by this platform architecture.

## Near-Zero Idle Cost Design

The initial platform must not require:

- A NAT Gateway
- Always-on EC2 instances
- An always-running ECS service
- An Application Load Balancer
- A conventional provisioned RDS database
- Provisioned Lambda concurrency
- Unnecessary VPC interface endpoints

The preferred services—S3, CloudFront, Cognito, API Gateway, Lambda, DynamoDB on-demand, queues, and
Step Functions—charge primarily for retained data or actual use.

At no activity, expected costs should consist mainly of:

- S3 storage for retained assets
- Route 53 hosted-zone and domain charges, if used
- Small amounts of retained logs, backups, or deployment artifacts

AWS Budgets and billing alerts must be configured during account setup. Resources should carry
project, environment, and cost-center tags. Log retention and S3 lifecycle rules must be explicit.

## Infrastructure as Code

### Decision: AWS CDK

AWS CDK is the selected implementation. It keeps infrastructure alongside the application in
GitHub and deploys standard CloudFormation stacks. Other infrastructure frameworks are not planned
for the initial deployment.

TypeScript is the recommended CDK language because it has the broadest examples and construct
ecosystem. Python CDK is also reasonable if using one language across the project is more valuable.

Suggested repository layout:

```text
infra/
  bin/
  lib/
  test/
src/
docs/
```

Suggested stack boundaries:

- `PantherFoundationStack`: storage, budgets, shared naming, and deployment access
- `PantherWebStack`: web hosting, authentication, and API
- `PantherProcessingStack`: queues, workflows, and on-demand processing

Console-created application resources are not authoritative and must be captured in CDK. Manual
account creation, root-user security, the first CDK bootstrap, and enabling organization-level IAM
Identity Center are documented exceptions because AWS does not expose those operations through
CDK. Installing and registering the local Docker runner is a non-AWS machine-bootstrap step,
documented in [the runner runbook](self-hosted-runner.md).

## Continuous Integration and Delivery

### Decision: Local first; automated CI deferred

The initial workflow uses laptop compute for tests, builds, CDK synthesis, infrastructure review,
and deployment. Automatic CI is intentionally disabled while the baseline infrastructure is being
established. Avoiding CI is preferable when local checks provide adequate confidence.

The GitHub Actions workflow is manually triggered and uses a one-job Docker runner on the owner's
MacBook. Frontend-affecting PRs require Playwright on that runner before merge; other PRs use CI
only when useful. It has no AWS credentials or
deployment permissions. See [the runner runbook](self-hosted-runner.md).

The delivery paths are:

1. **Laptop:** The normal path. Run checked-in scripts directly, authenticate with short-lived AWS
   credentials, inspect `cdk diff`, and deploy manually.
2. **Manual self-hosted workflow:** Check reviewed main or codex branches in a fresh Docker container.
3. **Another owned computer:** Move the same container setup off the MacBook later.
4. **CodeBuild on demand:** Retain only as an optional future fallback; do not deploy it initially.

The runner is repository-scoped and does not mount personal files, AWS credentials, or a Docker
socket. Only the owner can dispatch its workflow on reviewed main or codex branches in this repo.
Containers are not a complete
security boundary for hostile code; untrusted PR jobs must not run on this machine. Slow or delayed
builds are acceptable in exchange for avoiding hosted compute cost.

If CodeBuild is introduced later, Lambda compute mode is appropriate for checks that finish within
15 minutes and do not require Docker. CodePipeline is not required.

All build commands live in the repository and behave the same locally, in the manual GitHub
workflow, and on another owned runner.

## Delivery and Security

- If GitHub Actions deployments are added later, use OIDC for short-lived, narrowly scoped AWS
  credentials. Current CI only runs checks and synthesis; it cannot deploy.
- Laptop deployments use short-lived AWS credentials.
- Frontend-affecting PRs require a successful self-hosted Playwright run on their latest commit.
  Other PRs use local checks unless the manual workflow adds material confidence.
- The MacBook Docker runner is repository-scoped, disposable, and restricted to trusted workflows.
- Deployment roles follow least privilege and are separate from normal user access.
- The AWS root user has MFA and no access keys.
- Administrative access uses short-lived credentials.
- Private buckets block all public access.

## Initial Foundation Milestone

The first milestone is deliberately small. It enables asset uploads without committing to the
complete web application.

The operational procedure is maintained in [aws-foundation-runbook.md](aws-foundation-runbook.md).

1. Create the dedicated AWS account and secure root recovery access.
2. Use `us-west-2` as the primary AWS region and establish billing alerts. Global AWS resources are
   the only default exception; any additional-region resource requires an explicit, documented
   reason.
3. Bootstrap CDK and deploy a one-account AWS Organization from the laptop.
4. Enable organization-level IAM Identity Center in the console, then deploy its user and restricted
   administration and asset-uploader permission sets with CDK. Defer the
   GitHub OIDC provider and deployment role until remote deployment is actually needed.
5. Deploy the private and published S3 buckets with encryption, versioning, and lifecycle rules.
6. Verify an authenticated command-line upload to the private bucket.

Database tables and processing services can follow in later milestones. They are not required before
uploading or browsing the first assets.

## Initial Media Explorer Milestone

The first read-only explorer adds:

1. A private S3 bucket and CloudFront distribution for the static web application.
2. A Cognito user pool with self-registration disabled and two CDK-managed users.
3. An HTTP API with JWT authorization and an on-demand Lambda reader for private assets.
4. Five-minute S3 links for in-browser media previews.

It adds no VPC, NAT Gateway, EC2 instance, load balancer, database, or always-running service.

## Domain and DNS

The primary application domain is `panther.fourmajor.com`. Its DNS lives with the `fourmajor.com`
zone outside this account: a DNS-only CNAME points it at the CloudFront distribution, and the ACM
validation CNAME for the `PantherDomain` certificate is added there by hand when a certificate is
first requested. Validation is otherwise automatic and renewals need no further action.

The previous domain, `panther.place`, is retired. It stays on the distribution and certificate only
so that requests for it reach a path-preserving permanent redirect to the primary domain, and the
web app sends any browser that loads it to the same path on the primary domain. It is not renewed;
once its registration lapses, the legacy name, its certificate, and its hosted zone are removed.

The legacy domain was registered as follows. Route 53 domain registration is an unavoidable
manual API operation because CloudFormation and CDK do not support domain registrations. Route 53
also creates a temporary public hosted zone as a side effect. Panther creates its authoritative
hosted zone in the `PantherDomain` CDK stack; after registration completes, the registrar is pointed
at the CDK zone's name servers and the unused temporary zone is removed. This one-time registrar
coordination is the only DNS step outside CDK. All records are managed in CDK.

The hosted zone and CloudFront certificate are anchored in `us-east-1`. This is a documented
exception to Panther's `us-west-2` default because ACM certificates used by CloudFront must be in
`us-east-1`. Regional application services remain in `us-west-2`.

## Deferred Decisions

- DynamoDB access patterns and table design
- Web framework and hosting choice between Amplify and S3/CloudFront
- Transcription provider and processing runtime
- Retention periods for raw audio and intermediate artifacts
- Backup and disaster-recovery targets
- Rules governing promotion from private to published content
- Which owned computer will eventually replace the MacBook runner host

## Relevant AWS Documentation

- [Amazon S3 pricing](https://aws.amazon.com/s3/pricing/)
- [Amazon VPC pricing](https://aws.amazon.com/vpc/pricing/)
- [AWS Lambda pricing](https://aws.amazon.com/lambda/pricing/)
- [Amazon API Gateway pricing](https://aws.amazon.com/api-gateway/pricing/)
- [Amazon DynamoDB on-demand pricing](https://aws.amazon.com/dynamodb/pricing/on-demand/)
- [Aurora Serverless v2 automatic pause](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2-auto-pause.html)
- [Amazon Cognito pricing](https://aws.amazon.com/cognito/pricing/)
- [AWS CodeBuild pricing](https://aws.amazon.com/codebuild/pricing/)
- [CodeBuild builds using Lambda compute](https://docs.aws.amazon.com/codebuild/latest/userguide/lambda.html)
- [CodeBuild GitHub webhook events](https://docs.aws.amazon.com/codebuild/latest/userguide/github-webhook.html)
- [GitHub self-hosted runners](https://docs.github.com/en/actions/hosting-your-own-runners/managing-self-hosted-runners/about-self-hosted-runners)
