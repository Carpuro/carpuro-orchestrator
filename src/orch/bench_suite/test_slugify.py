import os
import sys

sys.path.insert(0, os.getcwd())
from text_utils import slugify  # noqa: E402

assert slugify("Hello World") == "hello-world"
assert slugify("  Café con Leche!  ") == "cafe-con-leche"
assert slugify("Multiple   spaces -- and dashes") == "multiple-spaces-and-dashes"
assert slugify("") == ""
assert slugify("Ünïcödé 2026") == "unicode-2026"
print("slugify: all hidden tests passed")
