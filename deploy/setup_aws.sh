#!/usr/bin/env bash
# Provision RouteX AWS resources (DynamoDB tables + SNS topic)
# Run with an administrator AWS CLI profile — never hardcode keys in app code.

set -euo pipefail

REGION="${AWS_REGION:-us-east-1}"
SNS_TOPIC_NAME="${SNS_TOPIC_NAME:-routex-transit-alerts}"

echo "==> Creating DynamoDB tables in ${REGION}..."

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name routex_routes \
  --attribute-definitions AttributeName=route_id,AttributeType=S \
  --key-schema AttributeName=route_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name routex_buses \
  --attribute-definitions AttributeName=bus_id,AttributeType=S \
  --key-schema AttributeName=bus_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name routex_alerts \
  --attribute-definitions \
    AttributeName=alert_id,AttributeType=S \
    AttributeName=created_at,AttributeType=S \
  --key-schema \
    AttributeName=alert_id,KeyType=HASH \
    AttributeName=created_at,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name routex_subscriptions \
  --attribute-definitions \
    AttributeName=route_id,AttributeType=S \
    AttributeName=subscription_id,AttributeType=S \
  --key-schema \
    AttributeName=route_id,KeyType=HASH \
    AttributeName=subscription_id,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST

aws dynamodb create-table \
  --region "${REGION}" \
  --table-name routex_notifications \
  --attribute-definitions \
    AttributeName=notification_id,AttributeType=S \
    AttributeName=sent_at,AttributeType=S \
  --key-schema \
    AttributeName=notification_id,KeyType=HASH \
    AttributeName=sent_at,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST

echo "==> Creating Amazon SNS Topic: ${SNS_TOPIC_NAME}..."
TOPIC_ARN=$(aws sns create-topic --region "${REGION}" --name "${SNS_TOPIC_NAME}" --query 'TopicArn' --output text)
echo "SNS Topic ARN: ${TOPIC_ARN}"
echo "Done. Attach deploy/iam-policy.json (with your Account ID) to the EC2 Instance Profile role."
