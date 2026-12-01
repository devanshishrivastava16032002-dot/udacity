"""
Customer Support AI Agent — Starter Code
==========================================
Your task is to complete this file by implementing all sections marked
with # TODO comments.

Reference the project instructions and rubric for guidance.
Work through each section yourself.

Run locally (after filling in config values):
  uv run main.py '{"prompt": "Hello", "customer_id": "CUST-123", "session_id": "s1"}'

Deploy to AgentCore:
  agentcore deploy

Invoke deployed agent:
  agentcore invoke '{"prompt": "Hello", "customer_id": "CUST-123", "session_id": "s1"}'
"""

# ── Imports ───────────────────────────────────────────────────────────────────
# These imports are provided. Do not remove them.
from strands import Agent, tool
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from bedrock_agentcore.memory import MemoryClient
from strands.models import BedrockModel
from strands.tools.mcp.mcp_client import MCPClient
from mcp.client.streamable_http import streamable_http_client
import argparse, json
import os, asyncio, boto3
from strands.hooks import (
    HookProvider, AfterInvocationEvent, HookRegistry, MessageAddedEvent,
)
import logging
import uuid
from typing import Dict
from bedrock_agentcore.tools.code_interpreter_client import code_session
from bedrock_agentcore.tools.browser_client import browser_session
from playwright.async_api import async_playwright
import math
from typing import Any


logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger("CSAI_Agent")

# ── TODO 1 — App Initialisation ───────────────────────────────────────────────
# Create a BedrockAgentCoreApp instance.
# This registers the ASGI server for AgentCore deployment.
# There must be exactly one instance per deployment.
#
# Hint: app = BedrockAgentCoreApp()

# TODO: Create the BedrockAgentCoreApp instance
app = BedrockAgentCoreApp()  # Replace this line


# Suppress interactive tool-consent prompts (required in headless deployments).
os.environ["BYPASS_TOOL_CONSENT"] = "true"


# ── TODO 2 — Configuration ────────────────────────────────────────────────────
# Replace the placeholder strings with your actual AWS resource values.
# You collected these in the infrastructure setup section of the project instructions.
#
# GATEWAY_URL format: https://<alias>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp
# This starter uses an unsigned MCP connection and therefore assumes the
# project Gateway is configured with the NONE authorizer.
# KB_ID       format: 10-character alphanumeric string from the KB console
# REGION:     your AWS region, e.g. "us-east-1"
# MEMORY_ID   format: shown in the AgentCore Memory console

GATEWAY_URL = "https://customersupportgateway-5pc5gcjqfw.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"
KB_ID = "TI4FQCSO0B"
REGION = "us-east-1"
MEMORY_ID = "CustomerSupportAgentMemory-1orQcYAkPV"


# ── TODO 3 — Model and Clients ────────────────────────────────────────────────
# Create:
#   1. A BedrockModel using model_id "global.us.amazon.nova-2-lite-v1:0"
#   2. A MemoryClient with region_name=REGION
#   3. A boto3 client for the "bedrock-agent-runtime" service in REGION
#
# Hint: model = BedrockModel(model_id=model_id)

model_id = "us.amazon.nova-2-lite-v1:0"

model = BedrockModel(model_id=model_id)

memory_client = MemoryClient(region_name=REGION)

_bedrock_runtime = boto3.client(
    "bedrock-agent-runtime",
    region_name=REGION
)


# ── TODO 4 — Namespace Helper ─────────────────────────────────────────────────
# Implement get_namespaces() to return a dict mapping strategy type to
# namespace template string.
#
# Steps:
#   1. Call mem_client.get_memory_strategies(memory_id) to get strategy list
#   2. Read the namespace from strategy["namespaceTemplates"][0].
#      For compatibility with older AgentCore responses, fall back to
#      strategy["namespaces"][0] when namespaceTemplates is absent.
#
# Example output:
#   { "SEMANTIC": "cs_agent/{actorId}/facts",
#     "USER_PREFERENCE": "cs_agent/{actorId}/preferences" }

def get_namespaces(mem_client: MemoryClient, memory_id: str) -> Dict:
    strategies = mem_client.get_memory_strategies(memory_id)

    namespaces = {}

    for strategy in strategies:
        strategy_type = strategy.get("type") or strategy.get("memoryStrategyType")

        namespace_templates = (
            strategy.get("namespaceTemplates")
            or strategy.get("namespaces")
            or []
        )

        if strategy_type and namespace_templates:
            namespaces[strategy_type] = namespace_templates[0]

    return namespaces


# ── TODO 5 — Memory Hook ──────────────────────────────────────────────────────
# Implement MemoryHook, a HookProvider subclass that adds long-term memory.
#
# The class needs:
#   __init__(self, actor_id, session_id, memory_client, memory_id)
#     — store all four as instance attributes
#     — call get_namespaces() and store the result as self.namespaces
#
#   retrieve_customer_context(self, event: MessageAddedEvent)
#     — only runs for plain-text user messages (not tool results)
#     — for each strategy namespace, call memory_client.retrieve_memories(
#          memory_id, namespace (formatted with actorId), query, top_k=5)
#     — collect non-empty memory texts tagged with their strategy type
#     — if any memories found, prepend them to the user message as:
#          "Customer Context:\n<memories>\n\n<original_message>"
#
#   save_support_interaction(self, event: AfterInvocationEvent)
#     — walk the message list backwards to find the last plain-text user
#       query and the last assistant response
#     — call memory_client.create_event(memory_id, actor_id, session_id,
#          messages=[(customer_query, "USER"), (agent_response, "ASSISTANT")])
#
#   register_hooks(self, registry: HookRegistry)
#     — register retrieve_customer_context on MessageAddedEvent
#     — register save_support_interaction on AfterInvocationEvent

class MemoryHook(HookProvider):
    """Long-term memory hook for the customer support agent."""

    def __init__(
        self,
        actor_id: str,
        session_id: str,
        memory_client: MemoryClient,
        memory_id: str,
    ):
        self.actor_id = actor_id
        self.session_id = session_id
        self.memory_client = memory_client
        self.memory_id = memory_id
        self.namespaces = get_namespaces(memory_client, memory_id)
        self.last_user_query = None

    @staticmethod
    def _get(obj: Any, key: str, default=None):
        return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)

    @classmethod
    def _text(cls, message: Any) -> str:
        content = cls._get(message, "content", []) or []
        parts = []
        for block in content:
            value = cls._get(block, "text")
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
        return "\n".join(parts).strip()

    def retrieve_customer_context(self, event: MessageAddedEvent):
        """Retrieve relevant memories and preserve the original customer query."""
        message = self._get(event, "message")
        if message is None or self._get(message, "role") != "user":
            return

        query = self._text(message)

        # Ignore empty tool-result messages.
        if not query or query.startswith("Customer Context:"):
            return

        self.last_user_query = query

        memories = []
        for strategy_type, template in self.namespaces.items():
            namespace = template.replace("{actorId}", self.actor_id)
            try:
                found = self.memory_client.retrieve_memories(
                    memory_id=self.memory_id,
                    namespace=namespace,
                    query=query,
                    actor_id=self.actor_id,
                    top_k=5,
                )
                for item in found or []:
                    content = self._get(item, "content")
                    if isinstance(content, dict):
                        content = content.get("text") or content.get("value")
                    if not content:
                        content = self._get(item, "text") or self._get(item, "memory")
                    if isinstance(content, str) and content.strip():
                        memories.append(f"[{strategy_type}] {content.strip()}")
            except Exception:
                logger.exception("Memory retrieval failed for strategy %s", strategy_type)

        if memories:
            combined = "Customer Context:\n" + "\n".join(memories) + "\n\n" + query
            content = self._get(message, "content", []) or []
            if content and isinstance(content[0], dict):
                content[0]["text"] = combined
            elif content and hasattr(content[0], "text"):
                content[0].text = combined
#

    def save_support_interaction(self, event: AfterInvocationEvent):
        """Save the customer query and assistant response to long-term memory."""
        try:
            result = self._get(event, "result")
            result_message = self._get(result, "message", result)
            agent_response = self._text(result_message)

            state = self._get(event, "invocation_state", {}) or {}
            messages = self._get(state, "messages", []) or []

            customer_query = self.last_user_query
            if not customer_query:
                for msg in messages:
                    if self._get(msg, "role") == "user":
                        candidate = self._text(msg)
                        if candidate and not candidate.startswith("Customer Context:"):
                            customer_query = candidate
                            break

            if not customer_query or not agent_response:
                logger.warning("Skipping memory save: query or response is empty")
                return

            self.memory_client.create_event(
                memory_id=self.memory_id,
                actor_id=self.actor_id,
                session_id=self.session_id,
                messages=[
                    (customer_query, "USER"),
                    (agent_response, "ASSISTANT"),
                ],
            )
            logger.info("Support interaction saved to memory")

        except Exception:
            logger.exception("Failed to save support interaction to memory")

    def register_hooks(self, registry: HookRegistry):
        registry.add_callback(MessageAddedEvent, self.retrieve_customer_context)
        registry.add_callback(AfterInvocationEvent, self.save_support_interaction)

# The docstring is the tool description — the model uses it to decide when
# to call this tool, so keep it clear and accurate.

@tool
def search_knowledge_base(query: str) -> str:
    """
    Search the Amazon product catalog and support knowledge base.
    Use this for product specifications, return policies, warranty
    information, loyalty program details, and order status definitions.

    Args:
        query: The question or topic to search for

    Returns:
        Relevant information retrieved from the knowledge base
    """
    if not KB_ID:
        return "Knowledge base not configured."
    try:
        response = _bedrock_runtime.retrieve(
            knowledgeBaseId=KB_ID,
            retrievalQuery={"text": query},
        )
        results = response.get("retrievalResults", [])
        chunks = [r.get("content", {}).get("text", "") for r in results]
        chunks = [chunk for chunk in chunks if chunk.strip()]
        return "\n---\n".join(chunks) if chunks else "No relevant information found in the knowledge base."
    except Exception:
        logger.exception("Knowledge Base retrieval failed")
        return "Knowledge Base search failed. Please try again."


# ── TODO 7 — Loyalty Discount Tool (Code Interpreter) ────────────────────────
# Implement calculate_loyalty_discount() using the @tool decorator.
#
# The tool must:
#   1. Build a self-contained Python code string that:
#        • Defines earn_rates: {"standard": 1, "device": 2, "fresh": 5}
#        • Defines tier_rates: {"Silver": 0.00, "Gold": 0.10, "Platinum": 0.15}
#        • Calculates points_redeemed (floor to nearest 500, cap at 50% of order)
#        • Calculates tier_discount (applied to subtotal after points)
#        • Calculates final_total, total_savings, points_earned, remaining_points
#        • Prints a JSON result dict
#   2. Execute the code with code_session(REGION).invoke("executeCode", {...})
#      using language="python" and clearContext=True
#   3. Return the first result event as a JSON string
#   4. Include a fallback that computes only the tier discount if the
#      Code Interpreter is unavailable

@tool
def calculate_loyalty_discount(
    loyalty_points: int,
    tier: str,
    order_total: float,
    product_category: str = "standard",
) -> str:
    """
    Calculate the loyalty discount for a customer order using the
    AgentCore Code Interpreter. Runs exact arithmetic in a secure sandbox.

    Args:
        loyalty_points:   Customer's current points balance
        tier:             Customer tier — Silver, Gold, or Platinum
        order_total:      Order total in USD
        product_category: standard, device, or fresh

    Returns:
        Full discount breakdown and final price
    """
    if order_total < 0 or loyalty_points < 0:
        return json.dumps({"error": "order_total and loyalty_points must be non-negative"})

    # The Knowledge Base confirms 100 points = $1 and minimum redemption is 500.
    inputs = {
        "loyalty_points": int(loyalty_points),
        "tier": tier,
        "order_total": float(order_total),
        "product_category": product_category.lower(),
    }
    code = f"""import json, math
loyalty_points = {inputs['loyalty_points']}
tier = {inputs['tier']!r}
order_total = {inputs['order_total']!r}
product_category = {inputs['product_category']!r}
points_per_dollar = 100
earn_rates = {{'standard': 1, 'device': 2, 'fresh': 5}}
tier_rates = {{'Silver': 0.00, 'Gold': 0.10, 'Platinum': 0.15}}
if tier not in tier_rates: raise ValueError('Unknown tier')
if product_category not in earn_rates: raise ValueError('Unknown product category')
max_points_value = order_total * 0.50
max_redeemable_points = int(max_points_value * points_per_dollar)
redeemable_points = min(loyalty_points, max_redeemable_points)
points_redeemed = (redeemable_points // 500) * 500 if redeemable_points >= 500 else 0
points_discount = points_redeemed / points_per_dollar
subtotal_after_points = max(0.0, order_total - points_discount)
tier_discount_pct = tier_rates[tier]
tier_discount = subtotal_after_points * tier_discount_pct
final_total = max(0.0, subtotal_after_points - tier_discount)
points_earned = int(math.floor(final_total * earn_rates[product_category]))
result = {{'points_redeemed': points_redeemed, 'points_discount': round(points_discount, 2), 'tier_discount_pct': tier_discount_pct * 100, 'tier_discount': round(tier_discount, 2), 'final_total': round(final_total, 2), 'total_savings': round(order_total-final_total, 2), 'points_earned': points_earned, 'remaining_points': loyalty_points-points_redeemed, 'new_points_balance': loyalty_points-points_redeemed+points_earned}}
print(json.dumps(result))
"""

    
    try:
        with code_session(REGION) as interpreter:
            response = interpreter.invoke(
                "executeCode",
                {
                    "code": code,
                    "language": "python",
                    "clearContext": True,
                },
            )

        stream = response.get("stream")
        if stream is None:
            raise RuntimeError("Code Interpreter returned no execution stream")

        for event in stream:
            result = event.get("result", {})

            if result.get("isError"):
                raise RuntimeError(
                    result.get("content", [{}])[0].get(
                        "text", "Code Interpreter execution failed"
                    )
                )

            structured = result.get("structuredContent", {})

            if structured.get("exitCode", 0) != 0:
                raise RuntimeError(
                    structured.get("stderr", "Code execution failed")
                )

            stdout = structured.get("stdout", "").strip()

            if not stdout:
                raise RuntimeError("Code Interpreter returned empty output")

            try:
                parsed = json.loads(stdout)
                return json.dumps(parsed)
            except json.JSONDecodeError:
                # Fallback: extract JSON from text content.
                for item in result.get("content", []):
                    value = item.get("text", "")
                    start = value.find("{")
                    end = value.rfind("}")
                    if start >= 0 and end > start:
                        return json.dumps(
                            json.loads(value[start:end + 1])
                        )

                raise RuntimeError(
                    f"Could not parse Code Interpreter output: {stdout}"
                )

        raise RuntimeError("Code Interpreter returned no events")
    except Exception as exc:
        logger.warning("Code Interpreter unavailable; using tier-only fallback: %s", exc)
        tier_rates = {"Silver": 0.00, "Gold": 0.10, "Platinum": 0.15}
        rate = tier_rates.get(tier, 0.0)
        discount = round(order_total * rate, 2)
        final_total = round(order_total - discount, 2)
        return json.dumps({
            "points_redeemed": 0,
            "points_discount": 0.0,
            "tier_discount_pct": rate * 100,
            "tier_discount": discount,
            "final_total": final_total,
            "total_savings": discount,
            "points_earned": int(math.floor(final_total * {"standard": 1, "device": 2, "fresh": 5}.get(product_category.lower(), 1))),
            "remaining_points": loyalty_points,
            "fallback_used": True,
            "fallback_reason": str(exc),
        })


# ── TODO 8 — Agent Entrypoint ─────────────────────────────────────────────────
# Implement the invoke() function decorated with @app.entrypoint.
#
# Steps:
#   1. Extract user_input, actor_id, and session_id from the payload
#      (generate a UUID if session_id is missing)
#   2. Instantiate MemoryHook for this actor/session
#   3. Instantiate AgentCoreBrowser(region=REGION)
#   4. Build the tools list: [search_knowledge_base, calculate_loyalty_discount,
#                              agent_core_browser.browser]
#   5. Connect to the Gateway via MCPClient, load gateway_tools, extend tools list
#   6. Create and invoke the Agent with all tools, hooks, and system_prompt
#   7. Return the text from the first content block of the response
#   8. Handle exceptions gracefully

@tool
async def browse_web(url: str) -> str:
    """Open a live webpage in an AgentCore browser session and return its title and visible text."""
    if not url.startswith(("https://", "http://")):
        return "Please provide a valid http or https URL."
    try:
        with browser_session(region=REGION) as browser_client:
            ws_url, headers = browser_client.generate_ws_headers()
            async with async_playwright() as playwright:
                browser = await playwright.chromium.connect_over_cdp(ws_url, headers=headers)
                page = await browser.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=60000)
                title = await page.title()
                body_text = await page.locator("body").inner_text(timeout=15000)
                await browser.close()
        return json.dumps({"url": url, "title": title, "text": body_text[:12000]})
    except Exception as exc:
        logger.exception("Browser navigation failed")
        return f"Browser navigation failed: {exc}"


@app.entrypoint
async def invoke(payload, context=None):
    """
    Main handler called by AgentCore for every incoming request.

    Expected payload keys:
      prompt      (str, required) — the customer's message
      customer_id (str, optional) — unique customer identifier
      session_id  (str, optional) — session identifier; generated if absent
    """
    try:
        user_input = payload.get("prompt") or payload.get("user_input")
        if not user_input:
            return "Error: payload must include a non-empty 'prompt'."
        actor_id = str(payload.get("customer_id") or payload.get("actor_id") or "anonymous")
        session_id = str(payload.get("session_id") or uuid.uuid4())

        hooks = [MemoryHook(actor_id, session_id, memory_client, MEMORY_ID)] if MEMORY_ID else []
        tools = [search_knowledge_base, calculate_loyalty_discount, browse_web]

        with MCPClient(transport_callable=lambda: streamable_http_client(GATEWAY_URL)) as mcp_client:
            gateway_tools = mcp_client.list_tools_sync()
            tools.extend(gateway_tools)
            system_prompt = """You are a helpful customer support agent. Use the Knowledge Base for product, return, warranty and loyalty policy facts. Use Gateway tools for customer and order lookups, refund status and refund actions. Use calculate_loyalty_discount for all loyalty calculations; do not calculate prices mentally. Use browse_web only when the customer asks you to inspect a live webpage. Never invent order, customer, refund or policy details. Clearly explain when a tool fails or returns no data."""
            agent = Agent(
                model=model,
                tools=tools,
                hooks=hooks,
                system_prompt=system_prompt,
            )
            result = await agent.invoke_async(user_input)
            content = getattr(result, "message", None)
            if content is not None:
                blocks = getattr(content, "content", []) or []
                for block in blocks:
                    value = block.get("text") if isinstance(block, dict) else getattr(block, "text", None)
                    if isinstance(value, str) and value.strip():
                        return value
            # Strands AgentResult commonly exposes the final text via string conversion.
            return str(result)
    except Exception as exc:
        logger.exception("Agent invocation failed")
        return f"I encountered an internal error while handling your request: {exc}"


# ── CLI entry point (do not modify) ──────────────────────────────────────────
def main():
    """Run one invocation from the command line for local testing."""
    parser = argparse.ArgumentParser()
    parser.add_argument("payload", type=str)
    args = parser.parse_args()
    response = asyncio.run(invoke(json.loads(args.payload)))
    print(response)


if __name__ == "__main__":
    app.run()
    # Uncomment the line below and comment app.run() for local CLI testing:
    # main()
