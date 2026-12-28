"""The JSON body parser: every API body is one JSON object (docs/spec.md section 11)."""

from __future__ import annotations

import json

from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser


class JSONObjectParser(JSONParser):
    """DRF's parser, minus the values that parse but break the code behind it.

    Views may rely on `request.data` being a dict whose every string can be stored and sent
    back as UTF-8. Refused here, once, because each would otherwise surface as a 500.
    """

    def parse(self, stream, media_type=None, parser_context=None):
        try:
            data = super().parse(stream, media_type=media_type, parser_context=parser_context)
            # "\ud800" alone is legal JSON but not text: no database or response can encode it.
            json.dumps(data, ensure_ascii=False).encode("utf-8")
        except RecursionError as exc:
            raise ParseError("The JSON is nested too deeply.") from exc
        except UnicodeEncodeError as exc:
            raise ParseError("A string holds an unpaired surrogate; send valid Unicode.") from exc
        if not isinstance(data, dict):
            raise ParseError("Expected a JSON object.")
        return data
