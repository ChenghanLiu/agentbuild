#include "agentbuild/impact.hpp"

#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
nlohmann::json read(const std::string& path) {
  std::ifstream input(path);
  if (!input) throw std::invalid_argument("Cannot open input: " + path);
  nlohmann::json value;
  input >> value;
  return value;
}
const char* usage =
    "Usage: agentbuild-impact --graph graph.json --metadata snapshot.json "
    "--expected-metadata expected.json --changed relative/path [--changed another/path]\n"
    "Metadata fields: workload_revision, query_targets (nonempty string array), "
    "configuration_fingerprint, toolchain_fingerprint.\n"
    "Exit 0: conservative candidate selection; 3: full validation required; "
    "2: invalid input/refused graph. JSON is written to stdout.\n";
}

int main(int argc, char** argv) {
  try {
    std::string graph, metadata, expected;
    std::vector<std::string> changed;
    for (int i = 1; i < argc; ++i) {
      const std::string option = argv[i];
      if (option == "--help") { std::cout << usage; return 0; }
      if (++i >= argc) throw std::invalid_argument("Missing option value");
      const std::string value = argv[i];
      if (option == "--graph" && graph.empty()) graph = value;
      else if (option == "--metadata" && metadata.empty()) metadata = value;
      else if (option == "--expected-metadata" && expected.empty()) expected = value;
      else if (option == "--changed") changed.push_back(value);
      else throw std::invalid_argument("Unknown or repeated option: " + option);
    }
    if (graph.empty() || metadata.empty() || expected.empty() || changed.empty()) {
      std::cerr << usage;
      throw std::invalid_argument("Required arguments missing");
    }
    const auto result = agentbuild::analyze_impact(read(graph), read(metadata), read(expected), changed);
    std::cout << result.dump(2) << '\n';
    return result.at("full_validation_required").get<bool>() ? 3 : 0;
  } catch (const std::exception& error) {
    std::cout << nlohmann::json{{"schema_version", 1}, {"selection_mode", "refused"},
                              {"full_validation_required", true}, {"error", error.what()},
                              {"interpretation", "Invalid input: refuse targeted selection; refresh metadata/graph or run full validation."}}.dump(2) << '\n';
    return 2;
  }
}
