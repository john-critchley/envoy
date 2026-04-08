#!/usr/bin/env python3
"""
MCP Client Setup - Connect to local gdata-server MCP endpoint
Tests and configures MCP connection for VS Code with Bearer token auth
"""

import os
import sys
import json

def get_mcp_config():
    """Generate VS Code MCP server configuration"""
    token = os.environ.get('MCP_BEARER_TOKEN', 'Lfh4Hp4UpFQsn8njf1EADEtiSpWxpZixzUZ2iVtNh_Y')
    
    config = {
        "mcpServers": {
            "gdata": {
                "command": "python3",
                "args": ["-m", "mcp.client.streamable_http", "--url", "http://localhost:8023/mcp/"],
                "env": {
                    "MCP_BEARER_TOKEN": token,
                    "MCP_ISSUER": "https://www.critchley.biz"
                }
            }
        }
    }
    return config

def test_mcp_connection():
    """Test MCP connection with curl"""
    import subprocess
    token = os.environ.get('MCP_BEARER_TOKEN', 'Lfh4Hp4UpFQsn8njf1EADEtiSpWxpZixzUZ2iVtNh_Y')
    
    cmd = [
        'curl', '-s', '-X', 'POST',
        '-H', f'Authorization: Bearer {token}',
        '-H', 'Content-Type: application/json',
        '-H', 'Accept: application/json, text/event-stream',
        '-d', json.dumps({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0.0.1"}
            }
        }),
        'http://localhost:8023/mcp/'
    ]
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        response = json.loads(result.stdout) if result.stdout else {}
        
        if 'error' in response:
            print(f"❌ MCP Server Error: {response['error']['message']}")
            return False
        elif 'result' in response:
            print("✅ MCP Connection Successful!")
            print(f"   Server Capabilities: {response['result'].get('capabilities', {})}")
            return True
        else:
            print("⚠️  Unexpected response:", json.dumps(response, indent=2)[:200])
            return False
    except Exception as e:
        print(f"❌ Connection Test Failed: {e}")
        return False

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'config':
        config = get_mcp_config()
        print(json.dumps(config, indent=2))
    elif len(sys.argv) > 1 and sys.argv[1] == 'test':
        success = test_mcp_connection()
        sys.exit(0 if success else 1)
    else:
        print("Usage:")
        print("  python mcp_client_setup.py config  - Show MCP configuration")
        print("  python mcp_client_setup.py test    - Test MCP connection")
