"""动态消息和自由文本的凭据掩码。结构化资源在各查询处先按允许字段投影。"""

import json
import re

MASK = "[REDACTED]"
SECRET = re.compile(
    r"password|passwd|passphrase|secret|token|credential|authorization|cookie|privatekey|accesskey|apikey|certificate|certcontent|saslusername|decodedkey|decodediv|keystore|truststore|keytab|authenticationkey|privacykey|communitystring|clientkey|signingkey|encryptionkey|signature"
)
ASSIGNMENT = re.compile(r"""([\w.-]+)["']?\s*[:=]""")
AUTH_TEXT = re.compile(
    r"-----BEGIN [^-\n]+-----|\b(?:Bearer|Basic)\s+[\w.~+/=-]+|[a-z][a-z0-9+.-]*://[^/\s?#@]+@", re.I
)


def sensitive(key):
    name = re.sub(r"[^a-z0-9]", "", str(key).lower())
    return name != "tokenizers" and (
        name
        in {
            "username",
            "pwd",
            "authentication",
            "authheader",
            "headers",
            "community",
            "keycontent",
            "sslkey",
            "cert",
            "clientcert",
            "authinfo",
            "sig",
            "sshkey",
            "tlskey",
            "tlscrt",
            "sslcert",
            "dsn",
            "passkey",
        }
        or SECRET.search(name)
    )


def redact(value):
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        named_secret = any(sensitive(value.get(k, "")) for k in ("name", "key", "field", "field_name")) or value.get(
            "type"
        ) in ("password", "encrypt")
        secret_document = str(value.get("kind", "")).lower() == "secret"
        result = {}
        for key, item in value.items():
            if secret_document and key in ("data", "stringData"):
                result[key] = MASK
            elif sensitive(key) and not (str(key).startswith("has_") and isinstance(item, bool)):
                result[key] = MASK
            elif named_secret and key in ("value", "default", "values", "default_value"):
                result[key] = MASK
            else:
                result[key] = redact(item)
        return result
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                clean = redact(parsed)
                if clean != parsed:
                    return json.dumps(clean, ensure_ascii=False)
        if AUTH_TEXT.search(value) or any(sensitive(m[1]) for m in ASSIGNMENT.finditer(value)):
            return MASK
    return value
