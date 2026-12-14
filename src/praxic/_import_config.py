"""Configuration codecs shared by Studio and the standalone generated entry."""

import configparser
import io
import json
import math
import re
import tomllib


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate key {key!r}")
        result[key] = value
    return result


def pointer(key):
    if not key:
        return []
    if not key.startswith("/") or re.search(r"~(?![01])", key):
        raise ValueError(f"Expected a JSON pointer such as /results/0, got {key!r}")
    return [part.replace("~1", "/").replace("~0", "~") for part in key[1:].split("/")]


def child(obj, key):
    if isinstance(obj, list):
        if not re.fullmatch("0|[1-9][0-9]*", key):
            raise ValueError(f"Expected an array index, got {key!r}")
        return int(key)
    if not isinstance(obj, dict):
        raise ValueError(f"Cannot select {key!r} inside a scalar")
    return key


def leaves(obj, prefix=""):
    if isinstance(obj, (dict, list)):
        for key, value in (obj.items() if isinstance(obj, dict) else enumerate(obj)):
            if isinstance(obj, dict) and not isinstance(key, str):
                raise ValueError("Config keys must be strings. Quote YAML keys such as 'on'.")
            part = str(key).replace("~", "~0").replace("/", "~1")
            yield from leaves(value, prefix + "/" + part)
    elif type(obj) in (str, int, float, bool) and (type(obj) != float or math.isfinite(obj)):
        yield prefix, obj
    else:
        raise ValueError(f"Expected text, boolean or finite number at {prefix}")


def ini_parser():
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    return parser


def read_config(path, text):
    ext = path.suffix.lower()
    if ext == ".json":
        obj = json.loads(text, object_pairs_hook=unique)
    elif ext == ".toml":
        obj = tomllib.loads(text)
    elif ext == ".ini":
        parser = ini_parser()
        try:
            parser.read_string(text)
        except configparser.Error as exc:
            raise ValueError(f"Invalid INI: {exc}") from exc
        if parser.defaults():
            raise ValueError("Use explicit INI sections instead of inherited DEFAULT keys")
        obj = {name: dict(parser[name]) for name in parser.sections()}
    elif ext in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise ValueError("Install PyYAML for YAML templates (praxic[imports])") from None

        class Loader(yaml.SafeLoader):
            def compose_node(self, parent, index):
                if self.check_event(yaml.AliasEvent):
                    raise ValueError("YAML aliases are unsupported")
                return super().compose_node(parent, index)

            def construct_mapping(self, node, deep=False):
                return unique(self.construct_pairs(node, deep=deep))

        try:
            obj = yaml.load(text, Loader=Loader)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML: {exc}") from exc
    else:
        raise ValueError("Choose a JSON, YAML, TOML or INI configuration template")
    if not isinstance(obj, dict):
        raise ValueError("Expected a mapping at the root of the configuration")
    return obj


def render_config(path, obj):
    ext = path.suffix.lower()
    if ext == ".toml":
        try:
            import tomli_w
        except ImportError:
            raise ValueError("Install tomli-w for TOML templates (praxic[imports])") from None
        return tomli_w.dumps(obj)
    if ext in (".yaml", ".yml"):
        import yaml
        return yaml.safe_dump(obj, sort_keys=False)
    if ext == ".ini":
        parser = ini_parser()
        parser.read_dict(obj)
        stream = io.StringIO()
        parser.write(stream)
        return stream.getvalue()
    return json.dumps(obj, indent=2, allow_nan=False)
