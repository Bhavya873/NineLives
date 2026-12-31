# Stands in for the Rust module (crates/nl-py), so that the type check gives one result
# whether or not it is built. Everything in it is untyped.
from _typeshed import Incomplete

def __getattr__(name: str) -> Incomplete: ...
