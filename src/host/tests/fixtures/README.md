# Envelope vectors

`envelope_vectors.h` contains deterministic test-only vectors generated independently
of the firmware. Regenerate them from the repository root with
`python3 src/host/tests/envelope_reference.py`, or verify the checked-in bytes with
`python3 src/host/tests/envelope_reference.py --check`.

Generation requires Python `cryptography` with Camellia and SM4 support, plus the
OpenSSL CLI with `aria-256-ecb` support. ARIA uses OpenSSL directly and is never
silently skipped. The C tests consume the checked-in header, so they do not need
the generator's dependencies.

Vectors cover each cipher individually and mixed stacks, including ARIA in the
middle and last positions. The invalid-wrap vectors have a valid envelope MAC,
so they exercise share-unwrapping rejection rather than MAC rejection.
