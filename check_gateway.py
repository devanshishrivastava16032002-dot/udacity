
import asyncio
from mcp.client.streamable_http import streamable_http_client
from mcp import ClientSession

URL = "https://customersupportgateway-5pc5gcjqfw.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"

async def main():
    async with streamable_http_client(URL) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            tools = await s.list_tools()
            names = [t.name for t in tools.tools]

            print("\nAVAILABLE TOOLS:")
            for name in names:
                print(f"  - {name}")

            order = next(n for n in names if n.endswith("get_order"))
            res = await s.call_tool(order, {"order_id": "ORD-001"})
            print("\nORDER RESPONSE:")
            print(res.content[0].text[:500])

            refund = next(
                n for n in names if n.endswith("check_refund_status")
            )
            res = await s.call_tool(refund, {"refund_id": "REF-TEST"})
            print("\nREFUND RESPONSE:")
            print(res.content[0].text[:500])

if __name__ == "__main__":
    asyncio.run(main())
