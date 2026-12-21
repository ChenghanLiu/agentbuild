$ErrorActionPreference='Stop'
$repoRoot=Split-Path $PSScriptRoot -Parent
$image='agentbuild/baseline:grpc-1.62.2-bazel-6.4.0'
& docker run --rm --memory 1g --cpus 1 --mount "type=bind,source=$repoRoot,target=/agentbuild,readonly" --mount type=volume,source=agentbuild-owned-cpp-build,target=/build -w /agentbuild $image bash -lc 'cmake -S /agentbuild -B /build -G Ninja -DCMAKE_CXX_COMPILER=clang++-14 -DCMAKE_BUILD_TYPE=Debug -DAGENTBUILD_SANITIZER=undefined && cmake --build /build -j1 && UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 ctest --test-dir /build --output-on-failure && python3 -m pytest tests -q -p no:cacheprovider'
if ($LASTEXITCODE -ne 0) { throw 'Owned component tests failed.' }
