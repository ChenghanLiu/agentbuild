#include "agentbuild/impact.hpp"

#include <gtest/gtest.h>
#include <stdexcept>

namespace {
using Json = nlohmann::json;
Json metadata() {
  return {{"workload_revision", "revision-a"}, {"query_targets", {"//:validation"}},
          {"configuration_fingerprint", "config-a"}, {"toolchain_fingerprint", "clang14"}};
}

Json chain() {
  Json graph{{"pathFragments", Json::array()}, {"artifacts", Json::array()},
             {"targets", {{{"id", 1}, {"label", "//:validation"}}}},
             {"depSetOfFiles", Json::array()}, {"actions", Json::array()}};
  const std::vector<std::string> names{"input.cc", "object.o", "program", "test.log"};
  for (unsigned i = 1; i <= names.size(); ++i) {
    graph["pathFragments"].push_back({{"id", i}, {"label", names[i - 1]}});
    graph["artifacts"].push_back({{"id", i}, {"pathFragmentId", i}});
  }
  const std::vector<std::string> mnemonics{"CppCompile", "CppLink", "TestRunner"};
  for (unsigned i = 1; i <= mnemonics.size(); ++i) {
    graph["depSetOfFiles"].push_back({{"id", i}, {"directArtifactIds", {i}}});
    graph["actions"].push_back({{"targetId", 1}, {"mnemonic", mnemonics[i - 1]},
                                 {"inputDepSetIds", {i}}, {"outputIds", {i + 1}}});
  }
  return graph;
}

TEST(Impact, ChainIncludesCompileLinkAndValidation) {
  auto result = agentbuild::analyze_impact(chain(), metadata(), metadata(), {"input.cc"});
  EXPECT_FALSE(result["full_validation_required"]);
  EXPECT_EQ(result["candidate_action_count"], 3);
  EXPECT_EQ(result["candidate_compile_count"], 1);
  EXPECT_EQ(result["validation_targets"], Json::array({"//:validation"}));
}

TEST(Impact, SharedDepSetsAndDiamondThroughMiddlemanAreTraversedOnce) {
  auto graph = chain();
  for (unsigned i = 5; i <= 6; ++i) {
    graph["pathFragments"].push_back({{"id", i}, {"label", "extra" + std::to_string(i)}});
    graph["artifacts"].push_back({{"id", i}, {"pathFragmentId", i}});
  }
  graph["depSetOfFiles"] = Json::array({
      {{"id", 1}, {"directArtifactIds", {1}}},
      {{"id", 2}, {"directArtifactIds", {2}}},
      {{"id", 3}, {"transitiveDepSetIds", {2}}},
      {{"id", 4}, {"directArtifactIds", {3, 5}}},
      {{"id", 5}, {"directArtifactIds", {6}}}});
  graph["actions"] = Json::array({
      {{"targetId", 1}, {"mnemonic", "Middleman"}, {"inputDepSetIds", {1}}, {"outputIds", {2}}},
      {{"targetId", 1}, {"mnemonic", "CppCompile"}, {"inputDepSetIds", {2, 3}}, {"outputIds", {3}}},
      {{"targetId", 1}, {"mnemonic", "CppCompile"}, {"inputDepSetIds", {3}}, {"outputIds", {5}}},
      {{"targetId", 1}, {"mnemonic", "CppLink"}, {"inputDepSetIds", {4}}, {"outputIds", {6}}},
      {{"targetId", 1}, {"mnemonic", "TestRunner"}, {"inputDepSetIds", {5}}, {"outputIds", {4}}}});
  auto result = agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc", "input.cc"});
  EXPECT_EQ(result["candidate_action_count"], 5);
  EXPECT_EQ(result["candidate_compile_count"], 2);
  EXPECT_EQ(result["candidate_actions"][0]["mnemonic"], "Middleman");
  EXPECT_EQ(result.dump(), agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}).dump());
}

TEST(Impact, ResolvesNestedPathFragments) {
  auto graph = chain();
  graph["pathFragments"].push_back({{"id", 10}, {"label", "src"}});
  graph["pathFragments"][0]["parentId"] = 10;
  auto result = agentbuild::analyze_impact(graph, metadata(), metadata(), {"src/input.cc"});
  EXPECT_EQ(result["candidate_compile_count"], 1);
}

TEST(Impact, UnknownChangeForcesAllExpectedValidation) {
  auto result = agentbuild::analyze_impact(chain(), metadata(), metadata(), {"missing.h"});
  EXPECT_TRUE(result["full_validation_required"]);
  EXPECT_EQ(result["validation_targets"], metadata()["query_targets"]);
}

TEST(Impact, EachStaleFingerprintAndScopeForcesFullValidation) {
  for (const auto& field : {"workload_revision", "configuration_fingerprint", "toolchain_fingerprint"}) {
    auto expected = metadata(); expected[field] = "different";
    EXPECT_TRUE(agentbuild::analyze_impact(chain(), metadata(), expected, {"input.cc"})["full_validation_required"]);
  }
  auto expected = metadata(); expected["query_targets"].push_back("//:another_test");
  auto result = agentbuild::analyze_impact(chain(), metadata(), expected, {"input.cc"});
  EXPECT_TRUE(result["full_validation_required"]);
  EXPECT_EQ(result["validation_targets"], Json::array({"//:another_test", "//:validation"}));
}

TEST(Impact, ChangedGeneratedOutputForcesFullValidation) {
  EXPECT_TRUE(agentbuild::analyze_impact(chain(), metadata(), metadata(), {"object.o"})["full_validation_required"]);
}

TEST(Impact, NoReachableTestsCannotBecomeEmptySuccess) {
  auto graph = chain(); graph["actions"][2]["mnemonic"] = "FileWrite";
  EXPECT_TRUE(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"})["full_validation_required"]);
}

TEST(Impact, RejectsDuplicateProducer) {
  auto graph = chain(); graph["actions"].push_back(graph["actions"][0]);
  EXPECT_THROW(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}), std::invalid_argument);
}

TEST(Impact, RejectsActionCycle) {
  auto graph = chain(); graph["depSetOfFiles"][0]["directArtifactIds"].push_back(4);
  EXPECT_THROW(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}), std::invalid_argument);
}

TEST(Impact, RejectsDependencySetCycle) {
  auto graph = chain(); graph["depSetOfFiles"][0]["transitiveDepSetIds"] = {2};
  graph["depSetOfFiles"][1]["transitiveDepSetIds"] = {1};
  EXPECT_THROW(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}), std::invalid_argument);
}

TEST(Impact, RejectsPathCycleAndUnusedMalformedEntries) {
  auto graph = chain();
  graph["pathFragments"].push_back({{"id", 10}, {"label", "unused"}, {"parentId", 10}});
  EXPECT_THROW(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}), std::invalid_argument);
}

TEST(Impact, RejectsDanglingReferences) {
  for (int variant = 0; variant < 6; ++variant) {
    auto graph = chain();
    if (variant == 0) graph["artifacts"][0]["pathFragmentId"] = 999;
    if (variant == 1) graph["depSetOfFiles"][0]["directArtifactIds"] = {999};
    if (variant == 2) graph["actions"][0]["targetId"] = 999;
    if (variant == 3) graph["actions"][0]["inputDepSetIds"] = {999};
    if (variant == 4) graph["actions"][0]["outputIds"] = {999};
    if (variant == 5) graph["actions"][0]["configurationId"] = 999;
    EXPECT_THROW(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}), std::invalid_argument);
  }
}

TEST(Impact, RejectsDuplicateIdsAndInvalidMetadata) {
  auto graph = chain(); graph["artifacts"].push_back(graph["artifacts"][0]);
  EXPECT_THROW(agentbuild::analyze_impact(graph, metadata(), metadata(), {"input.cc"}), std::invalid_argument);
  auto empty = metadata(); empty["query_targets"] = Json::array();
  EXPECT_THROW(agentbuild::analyze_impact(chain(), empty, metadata(), {"input.cc"}), std::invalid_argument);
}
}  // namespace
