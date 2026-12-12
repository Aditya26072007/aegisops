from fastmcp import FastMCP
import os
import re
import json
import subprocess
import httpx
from dotenv import load_dotenv
from datetime import datetime, timedelta, timezone
load_dotenv()
JAEGER_API_URL = os.getenv(
    "JAEGER_API_URL",
    "http://localhost:8080/jaeger/ui/api/v3/traces"
)
mcp=FastMCP("AegisOps Telemetry Server",
           instructions="Provides read-only access to approved Astronomy Shop ""container logs and Jaeger error traces.")
'''Allows only these services to be accessed'''
ALLOWED_SERVICES={
    "frontend",
    "frontend-proxy",
    "checkout",
    "payment",
    "cart",
    "product-catalog",
    "ad",
    "currency",
    "shipping"
}

def truncate_output(output:str)->str:
    """Keep the newest output within 6000 characters."""
    marker = "\n[OUTPUT TRUNCATED - newest data shown]\n"
    if len(output)>6000 :
        available = 6000 - len(marker)
        return marker + output[-available:]
    return output


#-----------------------------------------------------
# Resolves The Conatiner Name
#-----------------------------------------------------
def resolve_container_name(service:str)->list[str]:
    result=subprocess.run(["docker","ps","--format","{{.Names}}"],
                         capture_output=True,
                         text=True,
                         timeout=60,
                         shell=False,
                         check=False,
                         )
    if result.returncode!=0 :
        raise RuntimeError(f"Runtime error Container name couldnt be loaded{result.stderr.strip()}")
    container_names=result.stdout.strip().splitlines()
    # Match the service as a complete name component.
    # Examples:
    # otel-demo-payment-1
    # astronomy_shop_payment_1
    pattern = re.compile(
        rf"(?:^|[-_]){re.escape(service)}(?:[-_]\d+)?$"
    )
    matches = [
    container
    for container in container_names
    if pattern.search(container)]
    return matches


@mcp.tool
def get_container_logs(service_name:str,tail:int=100)->str:

    """
    Retrieve recent logs from all running Docker containers
    belonging to an approved Astronomy Shop service.

    Args:
        service_name: Approved service name, such as payment or checkout.
        tail: Number of recent log lines per container (10-200).

    Returns:
        Combined logs from matching containers, or an error message.
    """
    if not isinstance(service_name,str) or service_name not in ALLOWED_SERVICES :
        return "ACCESS DENIED"
    if not isinstance(tail, int) or isinstance(tail, bool):
        return "INVALID TAIL TYPE"
    tail=max(10,min(tail,200))
    try :
        container_names=resolve_container_name(service_name)
        if not container_names:
            return f"No container is active for {service_name}"
        all_logs = []
        for container_name in container_names:
            #Now get the logs
            result=subprocess.run(["docker","logs","--tail",str(tail),container_name],
                                  capture_output=True,
                                 text=True,
                                 shell=False,
                                 timeout=60,
                                 check=False)
            if result.returncode!=0:
                all_logs.append(
                    f"Error fetching logs from {container_name}: "
                    f"{result.stderr.strip()}"
                )
            else:
                output=(result.stdout+'\n'+result.stderr).strip()
                if output:
                    all_logs.append(f"\n--- Logs from {container_name} ---\n{output}")
        if not all_logs:
            return f"No logs found for {service_name}"
        return truncate_output("\n".join(all_logs))

    except subprocess.TimeoutExpired:
        return f"Timeout caused while loading docker container name"
    except Exception as e:
        return f"Error:{str(e)}"



# ------------------------------------------------
# Extract Error Details from OTLP Span
# ------------------------------------------------
def _extract_otlp_value(value_dict: dict) -> str:
    """Unwrap an OTLP AnyValue dictionary into a plain string."""
    if not isinstance(value_dict, dict):
        return str(value_dict)
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in value_dict:
            return str(value_dict[key])
    return ""


def extract_error(span: dict) -> str:
    """Extract useful error information from an OTLP v3 span."""
    messages = []

    # 1. Check OTLP span status message
    status_msg = span.get("status", {}).get("message")
    if status_msg:
        messages.append(str(status_msg))

    error_keys = {
        "exception.message",
        "exception.type",
        "error.message",
        "message",
        "event",
        "error",
        "error.object",
        "exception",
    }

    # 2. Check OTLP span events (where OpenTelemetry records exceptions)
    for event in span.get("events", []):
        for attr in event.get("attributes", []):
            key = str(attr.get("key", "")).lower()
            if key in error_keys:
                val = _extract_otlp_value(attr.get("value", {}))
                if val:
                    messages.append(val)

    # 3. Check span attributes as a fallback
    for attr in span.get("attributes", []):
        key = str(attr.get("key", "")).lower()
        if key in error_keys and key != "error":
            val = _extract_otlp_value(attr.get("value", {}))
            if val:
                messages.append(val)

    messages = list(dict.fromkeys(messages))
    return "; ".join(messages)


@mcp.tool
async def query_jaeger_errors(service_name: str, limit: int = 10) -> str:
    """
    Retrieve error traces from Jaeger v3 for an approved Astronomy Shop service.

    Args:
        service_name: Approved service name, such as payment or checkout.
        limit: Maximum number of traces to request (1-15).

    Returns:
        A summary of error spans containing trace IDs, operations,
        and extracted error messages.
    """
    if not isinstance(service_name, str) or service_name not in ALLOWED_SERVICES:
        return "ACCESS DENIED"
    if not isinstance(limit, int) or isinstance(limit, bool):
        return "INVALID LIMIT VALUE"

    limit = max(1, min(limit, 15))
    end_time = datetime.now(timezone.utc)
    start_time = end_time - timedelta(minutes=30)

    try:
        async with httpx.AsyncClient(timeout=7.0) as client:
            response = await client.get(
                JAEGER_API_URL,
                params={
                    "query.service_name": service_name,
                    "query.start_time_min": start_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "query.start_time_max": end_time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "query.num_traces": limit,
                },
            )
            if response.status_code == 404:
                return f"No traces found for {service_name}."
            response.raise_for_status()

            # Jaeger v3 gRPC-gateway streams newline-delimited JSON chunks
            chunks = [
                json.loads(line)
                for line in response.text.splitlines()
                if line.strip()
            ]

        if not chunks:
            return f"No traces found for {service_name}."

        messages = []
        for chunk in chunks:
            resource_spans = chunk.get("result", {}).get("resourceSpans", [])
            for resource_span in resource_spans:
                for scope_span in resource_span.get("scopeSpans", []):
                    for span in scope_span.get("spans", []):
                        status_code = span.get("status", {}).get("code")
                        attrs = span.get("attributes", [])

                        has_error = status_code in (2, "STATUS_CODE_ERROR") or any(
                            attr.get("key") == "error"
                            and (
                                attr.get("value", {}).get("boolValue") is True
                                or str(attr.get("value", {}).get("stringValue", "")).lower() == "true"
                            )
                            for attr in attrs
                        )
                        if not has_error:
                            continue

                        trace_id = span.get("traceId", "unknown")
                        operation = span.get("name", "unknown operation")
                        error_message = extract_error(span)

                        summary = f"Trace ID: {trace_id} | Operation: {operation}"
                        if error_message:
                            summary += f" | Error: {error_message}"

                        messages.append(summary)

        if not messages:
            return f"No error spans found for {service_name}."

        return truncate_output("\n".join(list(dict.fromkeys(messages))))

    except httpx.TimeoutException:
        return "JAEGER ERROR: Request timed out."
    except httpx.HTTPError as e:
        return f"JAEGER HTTP ERROR: {str(e)}"
    except (ValueError, TypeError):
        return "JAEGER ERROR: Invalid JSON response."
    except Exception as e:
        return f"JAEGER ERROR: {str(e)}"

#-------------------------------------------------
# START MCP SERVER
#-------------------------------------------------

if __name__=="__main__":
    mcp.run()
