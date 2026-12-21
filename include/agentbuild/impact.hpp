#pragma once

#include <string>
#include <vector>
#include <nlohmann/json.hpp>

namespace agentbuild {
// Imports Bazel's configured action graph. Results are conservative candidates,
// never an instruction to bypass Bazel's own dependency discovery or execution.
// Invalid graphs/metadata throw std::invalid_argument (or JSON parse errors).
nlohmann::json analyze_impact(const nlohmann::json& graph,
                              const nlohmann::json& metadata,
                              const nlohmann::json& expected_metadata,
                              const std::vector<std::string>& changed_paths);
}  // namespace agentbuild
