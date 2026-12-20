"""在注册时检查工具的参数说明，执行时复用同一份规则。"""

import json
from copy import deepcopy

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012


def check_references(resource, resolver):
    """只允许工具引用自身定义的子结构，避免校验时下载外部文件。"""
    if isinstance(resource.contents, bool):
        return
    for key in ("$ref", "$dynamicRef"):
        ref = resource.contents.get(key)
        if ref is None:
            continue
        if not ref.startswith("#"):
            raise ValueError("only local JSON Schema references are supported")
        try:
            resolver.lookup(ref)
        except Unresolvable as exc:
            raise ValueError(f"missing JSON Schema reference: {ref}") from exc
    for child in resource.subresources():
        check_references(child, resolver.in_subresource(child))


def compile_parameters(parameters):
    """检查参数是否是有效的对象结构，默认拒绝模型额外传入的顶层字段。"""
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        raise ValueError("tool parameters must describe an object")
    schema = deepcopy(parameters)
    schema.setdefault("additionalProperties", False)
    json.dumps(schema, allow_nan=False)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError(f"invalid tool schema: {exc.message}") from exc
    registry = Registry()
    resource = DRAFT202012.create_resource(schema)
    check_references(resource, registry.resolver_with_root(resource))
    return Draft202012Validator(schema, registry=registry)
