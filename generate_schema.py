#!/usr/bin/env python3
"""
generate_schema.py - Generate initial JSON schema from Pydantic models
"""
import yaml
from envoy_schema import EnvoyResponse
file_name="envoy_response_schema.yaml"
# Generate schema
schema = EnvoyResponse.model_json_schema()

# Pretty print to file
with open(file_name, 'w') as f:
    f.write(yaml.dump(schema))

print("Schema written to", file_name)
