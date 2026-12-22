import os

from dotenv import find_dotenv, load_dotenv

load_dotenv(find_dotenv())

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigateway as apigw,
    aws_budgets as budgets,
    aws_dynamodb as dynamodb,
    aws_lambda as _lambda,
    aws_logs as logs,
    aws_s3 as s3,
)
from constructs import Construct

DEFAULT_DEV_ORIGINS = [
    "http://localhost:5173",
    "http://localhost:5174",
    "http://localhost:8080",
    "http://localhost:3000",
]
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


class MemoraInfrastructureStack(Stack):
    """Serverless AWS CDK stack for Memora (FinOps Hard Cap <= $1.00 USD/month)."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._cors_config = self._resolve_cors_config()
        self._lambda_code = self._build_lambda_asset()

        # 1. Data & Storage Layer ($0.00/mo in dev Free Tier)
        self.memora_table = self._create_dynamodb_table()
        self.images_bucket = self._create_images_bucket()

        # 2. Compute Layer (8 scoped Lambdas with 3-day CloudWatch log retention)
        lambdas = self._create_lambda_functions()

        # 3. IAM Least Privilege Grants
        self._grant_least_privilege_iam(lambdas)

        # 4. API Gateway REST API
        self.api = self._create_api_gateway(lambdas)

        # 5. FinOps Guardrails (AWS Budget $1.00/mo cap with 80% & 100% alerts -> $0.00/mo)
        self._create_finops_budget()

        # 6. Stack Outputs
        CfnOutput(self, "ApiUrl", value=self.api.url)
        CfnOutput(self, "ImagesBucketName", value=self.images_bucket.bucket_name)
        CfnOutput(self, "DynamoTableName", value=self.memora_table.table_name)

    def _resolve_cors_config(self) -> dict:
        raw_origins = os.getenv("CORS_ALLOWED_ORIGINS", "").strip()
        if raw_origins:
            origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
            return {
                "api_origins": origins,
                "s3_origins": origins,
                "lambda_origins": ",".join(origins),
            }
        return {
            "api_origins": DEFAULT_DEV_ORIGINS,
            "s3_origins": ["*"],
            "lambda_origins": "*",
        }

    def _build_lambda_asset(self) -> _lambda.AssetCode:
        # Package strictly handlers/, services/, and shared/ (zero vendored bloat; stdlib + boto3)
        return _lambda.Code.from_asset(
            "lambda",
            exclude=[
                "*",
                "!handlers",
                "!handlers/**",
                "!services",
                "!services/**",
                "!shared",
                "!shared/**",
                "**/__pycache__",
                "**/*.pyc",
            ],
        )

    def _create_dynamodb_table(self) -> dynamodb.Table:
        table = dynamodb.Table(
            self,
            "MemoraTable",
            table_name="MemoraData",
            partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="TTL",
            removal_policy=RemovalPolicy.DESTROY,
        )
        table.add_global_secondary_index(
            index_name="GSI1-DueDate",
            partition_key=dynamodb.Attribute(name="GSI-1PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="GSI-1SK", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )
        return table

    def _create_images_bucket(self) -> s3.Bucket:
        return s3.Bucket(
            self,
            "MemoraImagesBucket",
            removal_policy=RemovalPolicy.DESTROY,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="ExpireTemporaryImagesAfter1Day",
                    enabled=True,
                    expiration=Duration.days(1),
                )
            ],
            cors=[
                s3.CorsRule(
                    allowed_methods=[
                        s3.HttpMethods.PUT,
                        s3.HttpMethods.POST,
                        s3.HttpMethods.GET,
                        s3.HttpMethods.HEAD,
                    ],
                    allowed_origins=self._cors_config["s3_origins"],
                    allowed_headers=["*"],
                    exposed_headers=["ETag"],
                    max_age=3000,
                )
            ],
        )

    def _make_lambda(
        self,
        logical_id: str,
        handler: str,
        environment: dict,
        timeout: Duration = Duration.seconds(10),
        memory_size: int = 256,
    ) -> _lambda.Function:
        log_group = logs.LogGroup(
            self,
            f"{logical_id}LogGroup",
            retention=logs.RetentionDays.THREE_DAYS,
            removal_policy=RemovalPolicy.DESTROY,
        )
        return _lambda.Function(
            self,
            logical_id,
            runtime=_lambda.Runtime.PYTHON_3_10,
            handler=handler,
            code=self._lambda_code,
            timeout=timeout,
            memory_size=memory_size,
            log_group=log_group,
            environment={
                "CORS_ALLOWED_ORIGINS": self._cors_config["lambda_origins"],
                **environment,
            },
        )

    def _create_lambda_functions(self) -> dict:
        gemini_model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
        table_env = {"TABLE_NAME": self.memora_table.table_name}

        return {
            "write_cards": self._make_lambda(
                "CreateCardFunction",
                handler="handlers.cards.handler",
                environment=table_env,
            ),
            "get_cards": self._make_lambda(
                "GetCardsFunction",
                handler="handlers.cards.handler",
                environment=table_env,
            ),
            "delete_cards": self._make_lambda(
                "DeleteCardFunction",
                handler="handlers.cards.handler",
                environment=table_env,
            ),
            "folders": self._make_lambda(
                "ManageFoldersFunction",
                handler="handlers.folders.handler",
                environment=table_env,
            ),
            "sm2": self._make_lambda(
                "Sm2CalculFunction",
                handler="handlers.review_sm2.handler",
                environment=table_env,
            ),
            "ai": self._make_lambda(
                "MemoraAiFunction",
                handler="handlers.ai.handler",
                timeout=Duration.seconds(29),
                memory_size=512,
                environment={
                    "GEMINI_API_KEY": os.getenv("GEMINI_API_KEY", ""),
                    "GEMINI_MODEL": gemini_model,
                    "TABLE_NAME": self.memora_table.table_name,
                    "BUCKET_NAME": self.images_bucket.bucket_name,
                },
            ),
            "presign": self._make_lambda(
                "PresignUrlFunction",
                handler="handlers.presign.handler",
                environment={"BUCKET_NAME": self.images_bucket.bucket_name},
            ),
            "cowork": self._make_lambda(
                "CoworkFunction",
                handler="handlers.cowork.handler",
                environment=table_env,
            ),
        }

    def _grant_least_privilege_iam(self, lambdas: dict) -> None:
        self.memora_table.grant_read_write_data(lambdas["write_cards"])
        self.memora_table.grant_read_data(lambdas["get_cards"])
        self.memora_table.grant_write_data(lambdas["delete_cards"])
        self.memora_table.grant_read_write_data(lambdas["folders"])
        self.memora_table.grant_read_write_data(lambdas["sm2"])
        self.memora_table.grant_write_data(lambdas["ai"])
        self.memora_table.grant_read_write_data(lambdas["cowork"])

        self.images_bucket.grant_put(lambdas["presign"])
        self.images_bucket.grant_read(lambdas["ai"])
        self.images_bucket.grant_delete(lambdas["ai"])

    def _create_api_gateway(self, lambdas: dict) -> apigw.RestApi:
        api = apigw.RestApi(
            self,
            "MemoraApi",
            rest_api_name="Memora API",
            deploy_options=apigw.StageOptions(
                throttling_rate_limit=10,
                throttling_burst_limit=20,
            ),
            default_cors_preflight_options=apigw.CorsOptions(
                allow_origins=self._cors_config["api_origins"],
                allow_methods=["OPTIONS", "GET", "POST", "PUT", "DELETE"],
                allow_headers=["Content-Type", "Authorization", "X-Memora-User-Id"],
                max_age=Duration.hours(1),
            ),
        )

        # /cards & /cards/review
        cards_resource = api.root.add_resource("cards")
        write_integration = apigw.LambdaIntegration(lambdas["write_cards"])
        cards_resource.add_method("POST", write_integration)
        cards_resource.add_method("PUT", write_integration)
        cards_resource.add_method("GET", apigw.LambdaIntegration(lambdas["get_cards"]))
        cards_resource.add_method("DELETE", apigw.LambdaIntegration(lambdas["delete_cards"]))

        review_resource = cards_resource.add_resource("review")
        review_resource.add_method("POST", apigw.LambdaIntegration(lambdas["sm2"]))

        # /ai
        ai_resource = api.root.add_resource("ai")
        ai_resource.add_method("POST", apigw.LambdaIntegration(lambdas["ai"]))

        # /folders
        folders_resource = api.root.add_resource("folders")
        folders_integration = apigw.LambdaIntegration(lambdas["folders"])
        folders_resource.add_method("POST", folders_integration)
        folders_resource.add_method("GET", folders_integration)
        folders_resource.add_method("DELETE", folders_integration)

        # /upload-url
        presign_resource = api.root.add_resource("upload-url")
        presign_resource.add_method("GET", apigw.LambdaIntegration(lambdas["presign"]))

        # /friends & /cowork
        cowork_integration = apigw.LambdaIntegration(lambdas["cowork"])
        friends_resource = api.root.add_resource("friends")
        friends_resource.add_method("GET", cowork_integration)
        friends_resource.add_method("POST", cowork_integration)
        friends_resource.add_method("DELETE", cowork_integration)

        cowork_resource = api.root.add_resource("cowork")
        cowork_resource.add_method("GET", cowork_integration)
        cowork_resource.add_method("POST", cowork_integration)
        cowork_resource.add_method("DELETE", cowork_integration)

        return api

    def _create_finops_budget(self) -> None:
        budget_alert_email = os.getenv("BUDGET_ALERT_EMAIL", "").strip()
        notifications = None
        if budget_alert_email:
            subscriber = budgets.CfnBudget.SubscriberProperty(
                subscription_type="EMAIL",
                address=budget_alert_email,
            )
            notifications = [
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        notification_type="ACTUAL",
                        comparison_operator="GREATER_THAN",
                        threshold=80,
                        threshold_type="PERCENTAGE",
                    ),
                    subscribers=[subscriber],
                ),
                budgets.CfnBudget.NotificationWithSubscribersProperty(
                    notification=budgets.CfnBudget.NotificationProperty(
                        notification_type="ACTUAL",
                        comparison_operator="GREATER_THAN",
                        threshold=100,
                        threshold_type="PERCENTAGE",
                    ),
                    subscribers=[subscriber],
                ),
            ]

        budgets.CfnBudget(
            self,
            "MemoraMonthlyFinOpsBudget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name="MemoraMonthlyFinOpsCap",
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(
                    amount=1.0,
                    unit="USD",
                ),
            ),
            notifications_with_subscribers=notifications,
        )
