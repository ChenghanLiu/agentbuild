#include "agentbuild/impact.hpp"

#include <algorithm>
#include <charconv>
#include <cstdint>
#include <deque>
#include <map>
#include <set>
#include <stdexcept>
#include <string_view>
#include <utility>

namespace agentbuild {
namespace {
using Json = nlohmann::json;
using Id = std::uint64_t;

void require(bool condition, const std::string& message) {
  if (!condition) throw std::invalid_argument(message);
}

Id id(const Json& value) {
  Id result = 0;
  if (value.is_number_unsigned()) result = value.get<Id>();
  else if (value.is_number_integer()) {
    const auto signed_id = value.get<std::int64_t>();
    require(signed_id > 0, "IDs must be positive");
    result = static_cast<Id>(signed_id);
  } else if (value.is_string()) {
    const auto text = value.get<std::string>();
    auto [end, error] = std::from_chars(text.data(), text.data() + text.size(), result);
    require(error == std::errc() && end == text.data() + text.size(), "Invalid ID string");
  } else throw std::invalid_argument("ID must be an integer or decimal string");
  require(result != 0, "IDs must be positive");
  return result;
}

std::string text(const Json& value) {
  require(value.is_string(), "Expected a string");
  auto result = value.get<std::string>();
  require(!result.empty(), "Empty string is not allowed");
  return result;
}

const Json& array(const Json& object, const char* field) {
  require(object.contains(field) && object.at(field).is_array(), std::string("Missing array: ") + field);
  return object.at(field);
}

std::vector<Id> ids(const Json& object, const char* field) {
  std::vector<Id> result;
  if (!object.contains(field)) return result;
  for (const auto& value : array(object, field)) result.push_back(id(value));
  return result;
}

std::map<Id, Json> index(const Json& graph, const char* field, bool optional = false) {
  std::map<Id, Json> result;
  if (optional && !graph.contains(field)) return result;
  for (const auto& item : array(graph, field)) {
    require(item.is_object() && item.contains("id"), std::string("Missing ID in ") + field);
    require(result.emplace(id(item.at("id")), item).second, std::string("Duplicate ID in ") + field);
  }
  return result;
}

struct Metadata {
  std::string revision, configuration, toolchain;
  std::set<std::string> targets;
  explicit Metadata(const Json& value)
      : revision(text(value.at("workload_revision"))),
        configuration(text(value.at("configuration_fingerprint"))),
        toolchain(text(value.at("toolchain_fingerprint"))) {
    require(value.is_object(), "Metadata must be an object");
    for (const auto& target : array(value, "query_targets")) {
      require(targets.insert(text(target)).second, "Duplicate metadata query target");
    }
    require(!targets.empty(), "Metadata must specify query targets");
  }
};

struct Action {
  Id target;
  std::string mnemonic;
  std::set<Id> inputs;
  std::vector<Id> outputs;
};

class Graph {
 public:
  std::map<Id, std::string> artifacts, target_labels;
  std::map<std::string, std::vector<Id>> by_path;
  std::vector<Action> actions;
  std::map<Id, std::size_t> producer;
  std::map<Id, std::set<std::size_t>> consumers;

  explicit Graph(const Json& source) {
    require(source.is_object(), "Graph must be an object");
    const auto fragments = index(source, "pathFragments");
    const auto files = index(source, "artifacts");
    const auto targets = index(source, "targets");
    const auto dep_sets = index(source, "depSetOfFiles");
    const auto configurations = index(source, "configuration", true);
    const auto rule_classes = index(source, "ruleClasses", true);
    std::map<Id, std::string> paths;
    std::map<Id, int> path_state;
    const auto resolve_path = [&](auto&& self, Id key, std::size_t depth) -> std::string {
      require(depth < 4096, "Path fragment depth exceeds limit");
      require(fragments.contains(key), "Dangling path fragment ID");
      require(path_state[key] != 1, "Cyclic path fragments");
      if (path_state[key] == 2) return paths.at(key);
      path_state[key] = 1;
      const auto& item = fragments.at(key);
      const auto label = text(item.at("label"));
      require(label.find('/') == std::string::npos && label.find('\\') == std::string::npos,
              "Path fragment label must be one component");
      require(label != "." && label != "..", "Ambiguous path fragment");
      auto resolved = item.contains("parentId")
          ? self(self, id(item.at("parentId")), depth + 1) + "/" + label : label;
      paths.emplace(key, resolved);
      path_state[key] = 2;
      return resolved;
    };
    // Validate every fragment and dependency set, including unused entries.
    for (const auto& [key, unused] : fragments) resolve_path(resolve_path, key, 0);
    for (const auto& [key, item] : files) {
      auto path = resolve_path(resolve_path, id(item.at("pathFragmentId")), 0);
      artifacts.emplace(key, path);
      by_path[path].push_back(key);
    }
    for (const auto& [key, item] : targets) {
      target_labels.emplace(key, text(item.at("label")));
      if (item.contains("ruleClassId")) {
        require(rule_classes.contains(id(item.at("ruleClassId"))), "Dangling rule class ID");
      }
    }
    std::map<Id, std::set<Id>> expanded;
    std::map<Id, int> dep_state;
    const auto expand = [&](auto&& self, Id key, std::size_t depth) -> const std::set<Id>& {
      require(depth < 4096, "Dependency set depth exceeds limit");
      require(dep_sets.contains(key), "Dangling dependency set ID");
      require(dep_state[key] != 1, "Cyclic dependency sets");
      if (dep_state[key] == 2) return expanded.at(key);
      dep_state[key] = 1;
      auto& result = expanded[key];
      for (const auto file : ids(dep_sets.at(key), "directArtifactIds")) {
        require(artifacts.contains(file), "Dangling dependency artifact ID");
        result.insert(file);
      }
      for (const auto child : ids(dep_sets.at(key), "transitiveDepSetIds")) {
        const auto& values = self(self, child, depth + 1);
        result.insert(values.begin(), values.end());
      }
      dep_state[key] = 2;
      return result;
    };
    for (const auto& [key, unused] : dep_sets) expand(expand, key, 0);
    for (const auto& item : array(source, "actions")) {
      Action action{id(item.at("targetId")), text(item.at("mnemonic")), {}, ids(item, "outputIds")};
      require(target_labels.contains(action.target), "Dangling action target ID");
      if (item.contains("configurationId")) {
        require(configurations.contains(id(item.at("configurationId"))), "Dangling configuration ID");
      }
      for (const auto key : ids(item, "inputDepSetIds")) {
        const auto& values = expand(expand, key, 0);
        action.inputs.insert(values.begin(), values.end());
      }
      std::set<Id> unique_outputs;
      for (const auto output : action.outputs) {
        require(artifacts.contains(output), "Dangling action output ID");
        require(unique_outputs.insert(output).second, "Duplicate action output ID");
        require(producer.emplace(output, actions.size()).second, "Duplicate artifact producer");
      }
      if (item.contains("primaryOutputId")) {
        require(unique_outputs.contains(id(item.at("primaryOutputId"))), "Primary output is not an action output");
      }
      for (const auto input : action.inputs) consumers[input].insert(actions.size());
      actions.push_back(std::move(action));
    }
    require(!actions.empty(), "Graph has no actions");
    std::vector<std::set<std::size_t>> dependents(actions.size());
    std::vector<std::size_t> indegree(actions.size());
    for (std::size_t i = 0; i < actions.size(); ++i) {
      std::set<std::size_t> dependencies;
      for (const auto input : actions[i].inputs) {
        if (producer.contains(input)) dependencies.insert(producer.at(input));
      }
      indegree[i] = dependencies.size();
      for (const auto dependency : dependencies) dependents[dependency].insert(i);
    }
    std::deque<std::size_t> ready;
    for (std::size_t i = 0; i < actions.size(); ++i) if (indegree[i] == 0) ready.push_back(i);
    std::size_t visited = 0;
    while (!ready.empty()) {
      auto i = ready.front(); ready.pop_front(); ++visited;
      for (const auto child : dependents[i]) if (--indegree[child] == 0) ready.push_back(child);
    }
    require(visited == actions.size(), "Cyclic action/artifact graph");
  }
};

Json full_validation(const Metadata& expected, const std::set<std::string>& reasons) {
  return Json{{"schema_version", 1}, {"selection_mode", "full_validation"},
              {"full_validation_required", true}, {"reasons", reasons},
              {"validation_targets", expected.targets},
              {"candidate_actions", Json::array()},
              {"interpretation", "No targeted selection is safe; run every expected validation target."}};
}
}  // namespace

Json analyze_impact(const Json& raw_graph, const Json& metadata,
                    const Json& expected_metadata, const std::vector<std::string>& changed_paths) {
  const Metadata snapshot(metadata), expected(expected_metadata);
  const Graph graph(raw_graph);
  require(!changed_paths.empty(), "At least one changed path is required");
  std::set<std::string> reasons;
  if (snapshot.revision != expected.revision) reasons.insert("workload_revision_mismatch");
  if (snapshot.configuration != expected.configuration) reasons.insert("configuration_fingerprint_mismatch");
  if (snapshot.toolchain != expected.toolchain) reasons.insert("toolchain_fingerprint_mismatch");
  if (snapshot.targets != expected.targets) reasons.insert("query_scope_mismatch");
  for (const auto& target : snapshot.targets) {
    const auto found = std::find_if(graph.target_labels.begin(), graph.target_labels.end(),
                                   [&](const auto& item) { return item.second == target; });
    require(found != graph.target_labels.end(), "Metadata target is absent from graph");
  }
  const std::set<std::string> changed(changed_paths.begin(), changed_paths.end());
  for (const auto& path : changed) {
    if (!graph.by_path.contains(path)) reasons.insert("unknown_changed_input:" + path);
    else for (const auto key : graph.by_path.at(path)) {
      if (graph.producer.contains(key)) reasons.insert("generated_output_changed:" + path);
    }
  }
  if (!reasons.empty()) return full_validation(expected, reasons);
  std::set<std::size_t> affected;
  std::deque<std::size_t> pending;
  const auto enqueue_consumers = [&](Id artifact) {
    if (graph.consumers.contains(artifact)) for (const auto consumer : graph.consumers.at(artifact)) {
      if (affected.insert(consumer).second) pending.push_back(consumer);
    }
  };
  for (const auto& path : changed) for (const auto key : graph.by_path.at(path)) enqueue_consumers(key);
  while (!pending.empty()) {
    auto i = pending.front(); pending.pop_front();
    for (const auto output : graph.actions[i].outputs) enqueue_consumers(output);
  }
  Json candidates = Json::array();
  std::map<std::string, std::size_t> mnemonics;
  std::set<std::string> validation_targets, affected_targets;
  for (const auto i : affected) {
    const auto& action = graph.actions[i];
    const auto& target = graph.target_labels.at(action.target);
    std::set<std::string> outputs;
    for (const auto output : action.outputs) outputs.insert(graph.artifacts.at(output));
    candidates.push_back({{"action_index", i + 1}, {"mnemonic", action.mnemonic},
                          {"target", target}, {"output_paths", outputs}});
    ++mnemonics[action.mnemonic];
    affected_targets.insert(target);
    if (action.mnemonic == "TestRunner") validation_targets.insert(target);
  }
  // Never interpret no reachable tests as permission to omit validation.
  if (validation_targets.empty()) return full_validation(expected, {"no_validation_root_reachable"});
  return Json{{"schema_version", 1}, {"selection_mode", "candidate_impact"},
              {"full_validation_required", false}, {"reasons", Json::array()},
              {"changed_paths", changed}, {"graph_action_count", graph.actions.size()},
              {"graph_artifact_count", graph.artifacts.size()},
              {"candidate_action_count", affected.size()},
              {"candidate_compile_count", mnemonics["CppCompile"]},
              {"candidate_mnemonics", mnemonics}, {"candidate_targets", affected_targets},
              {"validation_targets", validation_targets}, {"candidate_actions", candidates},
              {"interpretation", "Conservative configured-action candidates, not exact invalidations or executed work. Bazel remains the execution authority."}};
}
}  // namespace agentbuild
