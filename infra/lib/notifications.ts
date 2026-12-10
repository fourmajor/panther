import * as path from "node:path";
import {Duration,NestedStack,RemovalPolicy} from "aws-cdk-lib";
import {Construct} from "constructs";
import * as api from "aws-cdk-lib/aws-apigatewayv2";
import * as integrations from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as sources from "aws-cdk-lib/aws-lambda-event-sources";
import * as logs from "aws-cdk-lib/aws-logs";
import { PYTHON_RUNTIME } from "./lambda-runtimes";

export class Notifications extends NestedStack {
 /** Kept at 30 days: a workflow can wait up to 30 days for a worker and these logs describe its executions. */
 readonly executionLogs: logs.LogGroup;
 /**
  * Expiring log groups for Lambdas that would otherwise keep Lambda's auto-created group, which never expires.
  * They live in this nested stack because the parent stack is at CloudFormation's 500 resource limit.
  */
 readonly archiveApiLogs: logs.LogGroup;
 readonly archiveMaintenanceLogs: logs.LogGroup;
 private readonly httpApi: api.IHttpApi;
 private readonly authorizer: api.IHttpRouteAuthorizer;
 constructor(scope:Construct,id:string,props:{api:api.IHttpApi;authorizer:api.IHttpRouteAuthorizer}){
  super(scope,id);
  this.executionLogs=new logs.LogGroup(this,"ExecutionLogs",{retention:logs.RetentionDays.ONE_MONTH});
  const expiring=(id:string)=>new logs.LogGroup(this,id,{retention:logs.RetentionDays.ONE_WEEK,removalPolicy:RemovalPolicy.DESTROY});
  this.archiveApiLogs=expiring("ArchiveApiLogs");
  this.archiveMaintenanceLogs=expiring("ArchiveMaintenanceLogs");
  this.httpApi=props.api;
  this.authorizer=props.authorizer;
 }
 bind(props:{environment:Record<string,string>;index:dynamodb.ITable}){
  const table=new dynamodb.Table(this,"History",{partitionKey:{name:"pk",type:dynamodb.AttributeType.STRING},sortKey:{name:"sk",type:dynamodb.AttributeType.STRING},billingMode:dynamodb.BillingMode.PAY_PER_REQUEST,encryption:dynamodb.TableEncryption.DEFAULT,removalPolicy:RemovalPolicy.RETAIN});
  const code=lambda.Code.fromAsset(path.join(__dirname,"../../lambda/media-api"),{exclude:["**/__pycache__/**","**/*.pyc"]});
  const create=(name:string,handler:string)=>new lambda.Function(this,name,{runtime:PYTHON_RUNTIME,architecture:lambda.Architecture.ARM_64,code,handler,environment:{...props.environment,NOTIFICATIONS_TABLE:table.tableName},timeout:Duration.seconds(60),memorySize:256,logGroup:new logs.LogGroup(this,name+"Logs",{retention:logs.RetentionDays.ONE_WEEK})});
  const reader=create("Api","notifications.handler"),writer=create("Projection","notifications.project_handler");
  table.grant(reader,"dynamodb:GetItem","dynamodb:Query","dynamodb:UpdateItem","dynamodb:DeleteItem");
  table.grant(writer,"dynamodb:GetItem","dynamodb:PutItem");
  props.index.grant(writer,"dynamodb:Scan","dynamodb:GetItem");
  writer.addEventSource(new sources.DynamoEventSource(props.index,{startingPosition:lambda.StartingPosition.TRIM_HORIZON,batchSize:10,bisectBatchOnError:true,reportBatchItemFailures:true,retryAttempts:-1}));
  const view=new integrations.HttpLambdaIntegration("Notifications",reader),backfill=new integrations.HttpLambdaIntegration("NotificationBackfill",writer);
  for(const [name,url,method,integration]of [["List","/notifications",api.HttpMethod.GET,view],["Read","/notifications/read",api.HttpMethod.POST,view],["Rebuild","/notifications/rebuild",api.HttpMethod.POST,backfill]]as const){
   new api.HttpRoute(this,name,{httpApi:this.httpApi,routeKey:api.HttpRouteKey.with(url,method),authorizer:this.authorizer,integration});
  }
 }
}
