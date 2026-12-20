"""in-process toys (PLATFORM-SPEC.md §3 registration, lane A).

each module here is a toy that registers through
clown.registry.Registry.register_toy with a manifest dict + handlers,
no router edits. dice is the proof. this package deliberately does
not import its toys eagerly: clown.dispatch must never grow an import
path back into here, and registration is the coordinator's explicit
act, not an import side effect.
"""
