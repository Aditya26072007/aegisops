import asyncio
from fastmcp import Client

# Import your MCP server
from mcp_servers.telemetry_mcp import mcp
async def test_telemetry():
    async with Client(mcp) as client:
        print("\n========== MCP CONNECTION SUCCESSFUL ==========\n")
        #----------------------------
        #Tools Available
        #----------------------------
        tools= await client.list_tools()
        print("AVAILABLE MCP TOOLS:")

        for tool in tools:
            print(f"- {tool.name}: {tool.description}")
        # --------------------------------
        # Get payment container logs
        # --------------------------------

        print("\n========== TESTING DOCKER LOGS ==========\n")

        result = await client.call_tool(
            "get_container_logs",
            {
                "service_name": "payment",
                "tail": 20
            }
        )

        print("PAYMENT LOGS:")
        print(result)

        # --------------------------------
        # Query Jaeger error traces
        # --------------------------------

        print("\n========== TESTING JAEGER ==========\n")

        result = await client.call_tool(
            "query_jaeger_errors",
            {
                "service_name": "payment",
                "limit": 5
            }
        )

        print("JAEGER RESULTS:")
        print(result)

        # --------------------------------
        # Test invalid service
        # --------------------------------

        print("\n========== TESTING ACCESS CONTROL ==========\n")

        result = await client.call_tool(
            "get_container_logs",
            {
                "service_name": "unknown_service",
                "tail": 20
            }
        )

        print("INVALID SERVICE RESULT:")
        print(result)

if __name__=="__main__":
    asyncio.run(test_telemetry())
