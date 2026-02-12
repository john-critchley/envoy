#!/usr/bin/env python3
"""
inline_schema_refs.py - Automatically inline all $ref usage in a JSON Schema YAML file
"""

import yaml
import copy
import sys
from typing import Dict, Any, Union


def resolve_ref(ref_path: str, defs: Dict[str, Any]) -> Dict[str, Any]:
    """
    Resolve a $ref path like '#/$defs/EmailOut' to the actual definition.
    
    Args:
        ref_path: The $ref string (e.g., '#/$defs/EmailOut')
        defs: The $defs section of the schema
        
    Returns:
        The resolved definition
    """
    # Parse ref path: '#/$defs/EmailOut' -> ['EmailOut']
    if not ref_path.startswith('#/$defs/'):
        raise ValueError(f"Unsupported $ref format: {ref_path}")
    
    def_name = ref_path[len('#/$defs/'):]
    
    if def_name not in defs:
        raise ValueError(f"Definition not found: {def_name}")
    
    return copy.deepcopy(defs[def_name])


def inline_refs_recursive(obj: Union[Dict, Any], defs: Dict[str, Any]) -> Union[Dict, Any]:
    """
    Recursively find and inline all $ref occurrences in a schema object.
    
    Args:
        obj: Schema object (dict, list, or primitive)
        defs: The $defs section for resolving references
        
    Returns:
        Object with all $refs inlined
    """
    if isinstance(obj, dict):
        # Check if this object has a $ref
        if '$ref' in obj:
            # Replace this entire object with the referenced definition
            resolved = resolve_ref(obj['$ref'], defs)
            
            # If there were other properties alongside $ref (which causes OpenAI issues),
            # merge them into the resolved definition
            resolved_with_extras = copy.deepcopy(resolved)
            for key, value in obj.items():
                if key != '$ref':
                    # Merge non-$ref properties
                    resolved_with_extras[key] = value
            
            # Recursively process the resolved definition
            return inline_refs_recursive(resolved_with_extras, defs)
        else:
            # No $ref, process all values recursively
            result = {}
            for key, value in obj.items():
                result[key] = inline_refs_recursive(value, defs)
            return result
            
    elif isinstance(obj, list):
        # Process each item in the list
        return [inline_refs_recursive(item, defs) for item in obj]
    
    else:
        # Primitive value, return as-is
        return obj


def inline_schema_refs(schema: Dict[str, Any]) -> Dict[str, Any]:
    """
    Inline all $ref usage in a JSON Schema, removing the need for $defs.
    
    Args:
        schema: Original schema with $defs and $ref usage
        
    Returns:
        Schema with all $refs inlined and $defs section removed
    """
    # Get the definitions section
    defs = schema.get('$defs', {})
    
    if not defs:
        print("No $defs section found, returning schema unchanged.")
        return schema
    
    # Create a copy without the $defs section
    result = copy.deepcopy(schema)
    if '$defs' in result:
        del result['$defs']
    
    # Recursively inline all $refs
    return inline_refs_recursive(result, defs)


def main():
    """Main function to process YAML schema files."""
    if len(sys.argv) != 3:
        print("Usage: python inline_schema_refs.py input.yaml output.yaml")
        sys.exit(1)
    
    input_file = sys.argv[1]
    output_file = sys.argv[2]
    
    try:
        # Load input YAML
        print(f"Loading schema from {input_file}...")
        with open(input_file, 'r') as f:
            schema = yaml.safe_load(f)
        
        # Inline all refs
        print("Inlining all $ref usage...")
        inlined_schema = inline_schema_refs(schema)
        
        # Write output YAML
        print(f"Writing inlined schema to {output_file}...")
        with open(output_file, 'w') as f:
            yaml.dump(inlined_schema, f, indent=2, sort_keys=False, default_flow_style=False)
        
        print("Done!")
        
        # Print some stats
        original_refs = count_refs(schema)
        remaining_refs = count_refs(inlined_schema)
        print(f"Original $refs: {original_refs}")
        print(f"Remaining $refs: {remaining_refs}")
        
        if remaining_refs > 0:
            print("Warning: Some $refs could not be inlined!")
        
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)


def count_refs(obj: Union[Dict, Any]) -> int:
    """Count the number of $ref occurrences in a schema object."""
    count = 0
    
    if isinstance(obj, dict):
        if '$ref' in obj:
            count += 1
        for value in obj.values():
            count += count_refs(value)
    elif isinstance(obj, list):
        for item in obj:
            count += count_refs(item)
    
    return count


if __name__ == '__main__':
    main()
