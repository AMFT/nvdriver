# Vendored NVIDIA Open GPU Documentation headers

`clc3c0qmd.h` is NVIDIA's published Compute Work Descriptor 3.0 field table,
taken verbatim from the NVIDIA Open GPU Documentation repository:

    https://github.com/NVIDIA/open-gpu-doc
    classes/compute/clc3c0qmd.h  (master)
    sha256 761286640c931b8cea41e414dc8be5170bc60c50294b2b7b46ec1ed6c3db482b

It is MIT licensed and carries NVIDIA's copyright and permission notice in the
file header. It is vendored here so `tools/test_native_compute.sh` builds
against the published field macros on any host, without needing a checkout of
Open GPU Documentation or network access.

The file is self-contained: it includes no other headers, so nothing else from
Open GPU Documentation is required.

To build the oracle against a full Open GPU Documentation checkout instead,
point the test at it:

    OPEN_GPU_DOC_DIR=/path/to/open-gpu-doc/classes/compute sh tools/test_native_compute.sh
