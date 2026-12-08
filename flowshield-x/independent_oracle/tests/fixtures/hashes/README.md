# Frozen content-hash provenance

The three `*.canonical.txt` files hold the hand-built canonical JSON strings of
information-flow-contract.md section 6 (UTF-8, no trailing newline), written by hand from the contract.
Their digests below were produced by the external `shasum` tool, not by `independent_oracle`, and are
the frozen values asserted in `tests/test_canonical.py`.

Reproduce from this directory:

```
shasum -a 256 *.canonical.txt
```

Output when the values were frozen:

```
f2e07221089e42f9797d8a2eaa90240afbc0aa1f23cc6cf7ca97dffb1cc0ba38  audit.canonical.txt
94000c41f80d743b0ab4243a33e3739994074dc5325f14a3f59576810690a843  finance.canonical.txt
db348e9a41157fa5ecc08efacc343c7ae54cea8d9f05faeaf906790f1dd728c0  fulfillment.canonical.txt
```
