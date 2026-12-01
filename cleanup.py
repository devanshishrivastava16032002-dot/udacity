
import boto3
import argparse
import time
from botocore.exceptions import ClientError

# ---------------------------------------
# PROJECT RESOURCE IDENTIFIERS
# ---------------------------------------

ACCOUNT_ID = "066814589534"
REGION = "us-east-1"

RUNTIME_ID = "ai_support_agent-23drHl7OW7"
MEMORY_ID = "CustomerSupportAgentMemory-1orQcYAkPV"

KB_ID = "TI4FQCSO0B"
DATA_SOURCE_ID = "3DYETNL6MB"

S3_BUCKET = "csai-kb-066814589534-us-east-1"
VECTOR_BUCKET = "csai-product-vectors"
VECTOR_INDEX = "csai-product-index"

IAM_ROLE = "AmazonBedrockAgentCoreSDKRuntime-us-east-1-d8bede9e58"

LAMBDA_FUNCTIONS = [
    "order-tracker",
    "refund-processor"
]

GATEWAY_TARGET_NAMES = [
    "order-tracker",
    "refund-processor"
]

# ---------------------------------------
# ARGUMENTS
# ---------------------------------------

parser = argparse.ArgumentParser()
parser.add_argument(
    "--execute",
    action="store_true",
    help="Actually delete resources. Without this, only preview."
)
parser.add_argument(
    "--api-id",
    help="Exact API Gateway REST API ID to delete."
)
parser.add_argument(
    "--delete-role",
    action="store_true",
    help="Also delete the project IAM execution role."
)

args = parser.parse_args()
EXECUTE = args.execute

def log(message):
    print("\n" + message)

def delete_action(description, function):
    log(description)

    if not EXECUTE:
        print("  DRY RUN: no changes made")
        return

    try:
        function()
        print("  DELETION REQUEST SENT")
    except ClientError as e:
        print("  ERROR:", e)

# ---------------------------------------
# AWS SESSION AND ACCOUNT VALIDATION
# ---------------------------------------

session = boto3.Session(region_name=REGION)
sts = session.client("sts")

account = sts.get_caller_identity()["Account"]

if account != ACCOUNT_ID:
    raise SystemExit(
        f"Wrong AWS account: {account}. Expected {ACCOUNT_ID}. Stopping."
    )

print("=" * 55)
print("CUSTOMER SUPPORT AI AGENT CLEANUP")
print("Account:", account)
print("Region:", REGION)
print("Mode:", "DELETE" if EXECUTE else "DRY RUN")
print("=" * 55)

agentcore = session.client("bedrock-agentcore-control")
bedrock = session.client("bedrock-agent")
s3 = session.client("s3")
lambda_client = session.client("lambda")
apigateway = session.client("apigateway")

# ---------------------------------------
# 1. DISCOVER AND DELETE GATEWAY TARGETS
# ---------------------------------------

log("1. DISCOVERING GATEWAYS")

try:
    gateways = agentcore.list_gateways().get("items", [])

    for gateway in gateways:
        gateway_id = gateway.get("gatewayId")
        gateway_name = gateway.get("name", "")

        targets = agentcore.list_gateway_targets(
            gatewayIdentifier=gateway_id
        ).get("items", [])

        matching = [
            t for t in targets
            if t.get("name") in GATEWAY_TARGET_NAMES
        ]

        if not matching:
            continue

        print("Project Gateway:", gateway_name, gateway_id)

        for target in matching:
            target_id = target["targetId"]

            delete_action(
                f"Delete Gateway target: {target.get('name')}",
                lambda gid=gateway_id, tid=target_id:
                    agentcore.delete_gateway_target(
                        gatewayIdentifier=gid,
                        targetId=tid
                    )
            )

        # Delete Gateway only if every target belongs to this project.
        if len(matching) == len(targets):
            delete_action(
                f"Delete Gateway: {gateway_name}",
                lambda gid=gateway_id:
                    agentcore.delete_gateway(
                        gatewayIdentifier=gid
                    )
            )
        else:
            print(
                "Gateway retained because it contains other targets."
            )

except ClientError as e:
    print("Gateway discovery error:", e)

# ---------------------------------------
# 2. DELETE AGENTCORE RUNTIME
# ---------------------------------------

delete_action(
    "2. Delete AgentCore runtime",
    lambda: agentcore.delete_agent_runtime(
        agentRuntimeId=RUNTIME_ID
    )
)

# ---------------------------------------
# 3. DELETE MEMORY
# ---------------------------------------

delete_action(
    "3. Delete AgentCore Memory",
    lambda: agentcore.delete_memory(
        memoryId=MEMORY_ID
    )
)

# ---------------------------------------
# 4. DELETE KNOWLEDGE BASE DATA SOURCE
# ---------------------------------------

delete_action(
    "4. Delete Knowledge Base data source",
    lambda: bedrock.delete_data_source(
        knowledgeBaseId=KB_ID,
        dataSourceId=DATA_SOURCE_ID
    )
)

if EXECUTE:
    print("Waiting briefly for data source deletion...")
    time.sleep(10)

# ---------------------------------------
# 5. DELETE KNOWLEDGE BASE
# ---------------------------------------

delete_action(
    "5. Delete Knowledge Base",
    lambda: bedrock.delete_knowledge_base(
        knowledgeBaseId=KB_ID
    )
)

# ---------------------------------------
# 6. DELETE S3 VECTOR INDEX AND BUCKET
# ---------------------------------------

log("6. Delete S3 Vectors")

try:
    vectors = session.client("s3vectors")

    delete_action(
        "Delete S3 Vector index",
        lambda: vectors.delete_index(
            vectorBucketName=VECTOR_BUCKET,
            indexName=VECTOR_INDEX
        )
    )

    delete_action(
        "Delete S3 Vector bucket",
        lambda: vectors.delete_vector_bucket(
            vectorBucketName=VECTOR_BUCKET
        )
    )

except Exception as e:
    print("S3 Vectors error:", e)
    print("If this is an SDK version error, upgrade boto3 and retry.")

# ---------------------------------------
# 7. DELETE PROJECT S3 BUCKET
# ---------------------------------------

log("7. Delete project S3 bucket")

def empty_and_delete_bucket():
    bucket = boto3.resource("s3").Bucket(S3_BUCKET)
    bucket.objects.all().delete()
    bucket.object_versions.delete()
    bucket.delete()

delete_action(
    f"Empty and delete {S3_BUCKET}",
    empty_and_delete_bucket
)

# ---------------------------------------
# 8. DELETE PROJECT LAMBDA FUNCTIONS
# ---------------------------------------

for function_name in LAMBDA_FUNCTIONS:
    delete_action(
        f"Delete Lambda: {function_name}",
        lambda name=function_name:
            lambda_client.delete_function(
                FunctionName=name
            )
    )

# ---------------------------------------
# 9. API GATEWAY
# ---------------------------------------

log("9. API Gateway")

if args.api_id:
    delete_action(
        f"Delete API Gateway REST API: {args.api_id}",
        lambda: apigateway.delete_rest_api(
            restApiId=args.api_id
        )
    )
else:
    print("API Gateway candidates:")

    try:
        apis = apigateway.get_rest_apis().get("items", [])

        for api in apis:
            print(
                "  Name:", api.get("name"),
                "| ID:", api.get("id")
            )

        print(
            "No API deleted. Supply the exact project API ID "
            "using --api-id after checking the list."
        )

    except ClientError as e:
        print("API discovery error:", e)

# ---------------------------------------
# 10. OPTIONAL IAM ROLE DELETION
# ---------------------------------------

if args.delete_role:
    log("10. Delete project IAM role")

    iam = session.client("iam")

    try:
        attached = iam.list_attached_role_policies(
            RoleName=IAM_ROLE
        )["AttachedPolicies"]

        for policy in attached:
            iam.detach_role_policy(
                RoleName=IAM_ROLE,
                PolicyArn=policy["PolicyArn"]
            )

        inline = iam.list_role_policies(
            RoleName=IAM_ROLE
        )["PolicyNames"]

        for policy_name in inline:
            iam.delete_role_policy(
                RoleName=IAM_ROLE,
                PolicyName=policy_name
            )

        delete_action(
            f"Delete IAM role: {IAM_ROLE}",
            lambda: iam.delete_role(RoleName=IAM_ROLE)
        )

    except ClientError as e:
        print("IAM deletion error:", e)

else:
    print("\nIAM role preserved. Use --delete-role only if exclusive to this project.")

print("\n" + "=" * 55)
print("CLEANUP SCRIPT FINISHED")
print("Mode:", "DELETE" if EXECUTE else "DRY RUN")
print("=" * 55)
