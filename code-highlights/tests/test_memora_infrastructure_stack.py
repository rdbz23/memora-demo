import os
import unittest
from unittest.mock import patch
import aws_cdk as core
import aws_cdk.assertions as assertions

from memora_infrastructure.memora_infrastructure_stack import MemoraInfrastructureStack


class TestMemoraInfrastructureStack(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"BUDGET_ALERT_EMAIL": "finops@example.com"}, clear=False):
            app = core.App()
            stack = MemoraInfrastructureStack(app, "MemoraTestStack")
            cls.template = assertions.Template.from_stack(stack)

    def test_dynamodb_pay_per_request_with_gsi(self):
        self.template.has_resource_properties(
            "AWS::DynamoDB::Table",
            {
                "TableName": "MemoraData",
                "BillingMode": "PAY_PER_REQUEST",
                "TimeToLiveSpecification": {"AttributeName": "TTL", "Enabled": True},
                "GlobalSecondaryIndexes": assertions.Match.array_with(
                    [assertions.Match.object_like({"IndexName": "GSI1-DueDate"})]
                ),
            },
        )

    def test_s3_bucket_has_1_day_lifecycle_and_cors(self):
        self.template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "PublicAccessBlockConfiguration": {
                    "BlockPublicAcls": True,
                    "BlockPublicPolicy": True,
                    "IgnorePublicAcls": True,
                    "RestrictPublicBuckets": True,
                },
                "LifecycleConfiguration": {
                    "Rules": assertions.Match.array_with(
                        [assertions.Match.object_like({"Status": "Enabled", "ExpirationInDays": 1})]
                    )
                },
                "CorsConfiguration": {
                    "CorsRules": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "AllowedMethods": ["PUT", "POST", "GET", "HEAD"],
                                    "AllowedHeaders": ["*"],
                                    "MaxAge": 3000,
                                }
                            )
                        ]
                    )
                },
            },
        )

    def test_modular_handlers_and_ai_lambda_env(self):
        self.template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Handler": "handlers.ai.handler",
                "Environment": {
                    "Variables": assertions.Match.object_like(
                        {
                            "TABLE_NAME": assertions.Match.any_value(),
                            "BUCKET_NAME": assertions.Match.any_value(),
                            "GEMINI_MODEL": assertions.Match.any_value(),
                        }
                    )
                },
            },
        )
        self.template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Handler": "handlers.presign.handler"},
        )
        self.template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Handler": "handlers.review_sm2.handler"},
        )

    def test_all_lambda_log_groups_have_3_day_retention(self):
        self.template.resource_count_is("AWS::Logs::LogGroup", 8)
        self.template.all_resources_properties("AWS::Logs::LogGroup", {"RetentionInDays": 3})

    def test_cowork_lambda_and_api_throttling(self):
        self.template.has_resource_properties(
            "AWS::Lambda::Function",
            {"Handler": "handlers.cowork.handler"},
        )
        self.template.has_resource_properties(
            "AWS::ApiGateway::Stage",
            {
                "MethodSettings": assertions.Match.array_with(
                    [assertions.Match.object_like({"ThrottlingRateLimit": 10, "ThrottlingBurstLimit": 20})]
                )
            },
        )

    def test_finops_budget_alerts_at_80_and_100_percent_and_zero_blacklisted_resources(self):
        self.template.has_resource_properties(
            "AWS::Budgets::Budget",
            {
                "Budget": assertions.Match.object_like(
                    {
                        "BudgetName": "MemoraMonthlyFinOpsCap",
                        "BudgetLimit": {"Amount": 1, "Unit": "USD"},
                    }
                ),
                "NotificationsWithSubscribers": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {"Notification": assertions.Match.object_like({"Threshold": 80})}
                        ),
                        assertions.Match.object_like(
                            {"Notification": assertions.Match.object_like({"Threshold": 100})}
                        ),
                    ]
                ),
            },
        )
        self.template.resource_count_is("AWS::EC2::NatGateway", 0)
        self.template.resource_count_is("AWS::EC2::Instance", 0)
        self.template.resource_count_is("AWS::RDS::DBInstance", 0)
        self.template.resource_count_is("AWS::ElastiCache::CacheCluster", 0)


if __name__ == "__main__":
    unittest.main()
