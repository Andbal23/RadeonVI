# Disabled replacements

These hand-written mesh shaders shipped in v0.4.6–v0.4.8 and are not built or shipped since v0.4.9,
because they cause vertex explosions on palms, plants and ground cover (issue #16). The layer uses
its own translated shader for these hashes instead.

- `adc5c689b0552cc2` rigid prop foliage, `89a622617919c92a` skinned prop foliage (both use `foliage_mesh_common.hlsli`)
- `a6a6702e5c2a8ba9` ground cover
- `b7a81f5b96f4ca93` PBR meshlet shader (removed with the others in the user test that cleared the bug; not shown to be faulty)

The three foliage replacements use the shared view-heap layout when compiled with `-I shaders/replace`.
That selects the correct heap-view and null slots for both the 1M and 2M builds.

Packed meshlet handling still needs validation. The translated ground-cover shader also chooses
the descriptor from the vertex-side slot and uses its counts when forming primitive indices. Compare
the replacement and translated shader in a matching foliage scene before returning a file to `../replace/`.
