cmake_minimum_required(VERSION 3.22)
project(AgentBuild VERSION 0.1.0 LANGUAGES CXX)

include(FetchContent)
set(JSON_BuildTests OFF CACHE BOOL "" FORCE)
FetchContent_Declare(nlohmann_json
  URL https://github.com/nlohmann/json/releases/download/v3.11.3/json.tar.xz
  URL_HASH SHA256=d6c65aca6b1ed68e7a182f4757257b107ae403032760ed6ef121c9d55e81757d)
FetchContent_MakeAvailable(nlohmann_json)

add_library(agentbuild_impact src/impact.cpp)
target_include_directories(agentbuild_impact PUBLIC include)
target_compile_features(agentbuild_impact PUBLIC cxx_std_20)
target_link_libraries(agentbuild_impact PUBLIC nlohmann_json::nlohmann_json)
target_compile_options(agentbuild_impact PRIVATE -Wall -Wextra -Wpedantic -Werror)
add_executable(agentbuild-impact src/impact_main.cpp)
target_link_libraries(agentbuild-impact PRIVATE agentbuild_impact)

set(AGENTBUILD_SANITIZER "" CACHE STRING "Sanitizer: address, undefined, or thread")
set_property(CACHE AGENTBUILD_SANITIZER PROPERTY STRINGS "" address undefined thread)
if(AGENTBUILD_SANITIZER)
  if(NOT AGENTBUILD_SANITIZER MATCHES "^(address|undefined|thread)$")
    message(FATAL_ERROR "Unsupported sanitizer")
  endif()
  target_compile_options(agentbuild_impact PUBLIC -fsanitize=${AGENTBUILD_SANITIZER} -fno-omit-frame-pointer)
  target_link_options(agentbuild_impact PUBLIC -fsanitize=${AGENTBUILD_SANITIZER})
endif()

include(CTest)
if(BUILD_TESTING)
  FetchContent_Declare(googletest
    URL https://github.com/google/googletest/archive/refs/tags/v1.14.0.tar.gz
    URL_HASH SHA256=8ad598c73ad796e0d8280b082cebd82a630d73e73cd3c70057938a6501bba5d7)
  FetchContent_MakeAvailable(googletest)
  add_executable(impact_tests tests/cpp/impact_test.cpp)
  target_link_libraries(impact_tests PRIVATE agentbuild_impact GTest::gtest_main)
  include(GoogleTest)
  gtest_discover_tests(impact_tests)
endif()
