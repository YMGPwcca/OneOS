# OneiOS GPU driver candidates

The iOS page now has a GPU drivers row. The Android app can import an NGPUADD2 file through the document picker, check bounded compressed entries, paths, arm64e Mach-O headers, the declared guest target, manifest format and payload hashes, then store at most eight candidates in its private content-addressed library. Candidates can be inspected and removed. No extraction, root verb, trust change, boot change, activation or automatic download is provided.

The parser is pure Kotlin/JVM. Its exact source was compiled with kotlinc and exercised against seven host fixtures (valid, ELF, traversal, duplicate, wrong target, truncated, trailing data). The Android UI itself has not yet been built. Hashes and Mach-O headers establish consistency, not authenticity or code-signature trust. Image-specific trust/cache admission must still be implemented and qualified before enabling selection of an active driver.

This branch is deliberately separate from the stock owner/switcher revision pinned by OneiOS's physically observed recovery workflow.
