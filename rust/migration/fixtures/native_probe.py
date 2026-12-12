"""Minimal packaged-native probe: import + call the PyO3 extension."""
import json
import fastprompter_native as native

print(json.dumps({
    "version": native.__version__,
    "api": native.BACKEND_API,
    "tags": native.extract_tags("#Packaged #todo"),
    "line": native.tags_in_line("buy milk #todo"),
}))
