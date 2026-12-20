// ABI 2 deterministic workload generator.
//
//   railv2_gen <world.world> <out.load> --scenario daily|spring|refund_wave
//              [--seed N] [--count N]
//
// Uses the shared integer-only Rng so output is byte-identical on every
// platform. Order IDs stay runtime-local (LIVE is replaced by the harness).
#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <set>
#include <stdexcept>
#include <string>
#include <tuple>
#include <utility>
#include <vector>

#include "rng.h"
#include "world.h"

namespace {

using namespace railtools;
using namespace std;

constexpr uint64_t kLive = UINT64_MAX;

class Generator {
 public:
  Generator(const World& world, const string& scenario, uint64_t seed)
      : world_(world), scenario_(scenario), rng_(seed) {
    const size_t train_count = world_.trains.size();
    for (uint32_t t = 0; t < std::min<size_t>(12, train_count); ++t) hot_.push_back(t);
    at_.resize(world_.station_names.size());
    for (uint32_t t = 0; t < train_count; ++t) {
      const auto& stops = world_.trains[t].stops;
      for (size_t i = 0; i + 1 < stops.size(); ++i) at_[stops[i].station].push_back({t, uint32_t(i)});
    }
    if (scenario_ == "daily") {
      q_end_ = 30; b_end_ = 65; e_end_ = 85;
    } else if (scenario_ == "spring") {
      q_end_ = 30; b_end_ = 60; e_end_ = 85;
    } else if (scenario_ == "refund_wave") {
      q_end_ = 25; b_end_ = 50; e_end_ = 70;
    } else {
      throw runtime_error("unknown scenario: " + scenario_);
    }
  }

  void write(ostream& out, uint64_t count) {
    vector<string> prefill, quiet;
    if (scenario_ != "daily") {
      for (uint32_t t : hot_) {
        const auto& stops = world_.trains[t].stops;
        if (scenario_ == "spring") {
          for (int i = 0; i < 20; ++i)
            prefill.push_back("B 1 " + to_string(t) + " 0 " + to_string(stops.front().station) + " " +
                              to_string(stops.back().station) + " 0 1 0 0");
        } else {
          for (int i = 0; i < 24; ++i) {
            uint64_t a = rng_.below(stops.size() - 1);
            uint64_t b = a + 1 + rng_.below(stops.size() - 1 - a);
            prefill.push_back("B 1 " + to_string(t) + " 0 " + to_string(stops[a].station) + " " +
                              to_string(stops[b].station) + " 0 1 0 0");
          }
        }
      }
    }
    out << "RAILV2 2\n";
    out << "PREFILL " << prefill.size() << '\n';
    for (const auto& line : prefill) out << line << '\n';
    out << "MAIN " << count << '\n';
    for (uint64_t i = 0; i < count; ++i) {
      const bool hot = scenario_ != "daily" && rng_.below(1000) < 800;
      const uint64_t roll = rng_.below(100);
      if (roll < q_end_) {
        uint32_t origin, destination;
        if (hot) {
          auto leg = random_leg(true);
          origin = std::get<2>(leg);
          destination = std::get<3>(leg);
        } else {
          origin = uint32_t(rng_.below(world_.station_names.size()));
          destination = uint32_t(rng_.below(world_.station_names.size() - 1));
          if (destination >= origin) ++destination;
        }
        uint32_t earliest = hot ? uint32_t(300 + rng_.below(900)) : uint32_t(rng_.below(4320));
        out << "Q " << origin << ' ' << destination << ' ' << earliest << ' ' << (1 + rng_.below(5))
            << ' ' << rng_.below(3) << ' ' << (1 + rng_.below(5)) << '\n';
      } else if (roll < b_end_) {
        out << "B " << book(hot) << '\n';
      } else if (roll < e_end_) {
        const uint32_t mask = masks_[rng_.below(4)];
        out << "E " << kLive << ' ' << mask << ' ' << book(hot) << '\n';
      } else {
        out << "R " << kLive << ' ' << masks_[rng_.below(4)] << '\n';
      }
    }
    out << "QUIET 128\n";
    for (int i = 0; i < 64; ++i) {
      auto leg = random_leg(false);
      out << "Q " << std::get<2>(leg) << ' ' << std::get<3>(leg) << ' ' << (std::get<1>(leg) * 1440 + 300)
          << " 5 0 1\n";
      out << "B " << book(false) << '\n';
    }
    out << "END\n";
  }

 private:
  using LegRef = std::tuple<uint32_t, uint32_t, uint32_t, uint32_t>;

  LegRef random_leg(bool hot) {
    const uint32_t t = hot ? hot_[rng_.below(hot_.size())] : uint32_t(rng_.below(world_.trains.size()));
    const auto& stops = world_.trains[t].stops;
    const uint64_t a = rng_.below(stops.size() - 1);
    const uint64_t b = a + 1 + rng_.below(stops.size() - 1 - a);
    const uint32_t day = hot ? 0 : uint32_t(rng_.below(3));
    return {t, day, stops[a].station, stops[b].station};
  }

  string book(bool hot) {
    struct Route {
      uint32_t train, day, from, to;
    };
    vector<Route> route;
    {
      auto [t, day, from, to] = random_leg(hot);
      route.push_back({t, day, from, to});
    }
    set<uint32_t> nodes{route.front().from, route.front().to};
    const int extra = kExtras[rng_.below(5)];
    for (int n = 0; n < extra; ++n) {
      const Route last = route.back();
      int64_t ready = int64_t(last.day) * 1440;
      const auto& prev_stops = world_.trains[last.train].stops;
      for (const auto& stop : prev_stops) {
        if (stop.station == last.to) {
          ready += stop.arrive;
          break;
        }
      }
      ready += 30;
      const auto& options = at_[last.to];
      const size_t attempts = std::min<size_t>(24, options.size());
      bool extended = false;
      for (size_t attempt = 0; attempt < attempts; ++attempt) {
        const auto [nt, a] = options[rng_.below(options.size())];
        const int64_t diff = ready - world_.trains[nt].stops[a].depart;
        const int64_t nd = diff <= 0 ? 0 : (diff + 1439) / 1440;
        if (nd >= 3) continue;
        bool duplicate = false;
        for (const auto& r : route) {
          if (r.train == nt && r.day == uint32_t(nd)) duplicate = true;
        }
        if (duplicate) continue;
        const auto& stops = world_.trains[nt].stops;
        const uint64_t b = a + 1 + rng_.below(stops.size() - 1 - a);
        const uint32_t end = stops[b].station;
        if (nodes.count(end)) continue;
        route.push_back({nt, uint32_t(nd), last.to, end});
        nodes.insert(end);
        extended = true;
        break;
      }
      if (!extended) break;
    }
    static const int kClasses[] = {0, 1, 2, 2, 2};
    const uint32_t cls = hot ? 0 : uint32_t(kClasses[rng_.below(5)]);
    const uint32_t pax = uint32_t(1 + rng_.below(5));
    const uint32_t windows = uint32_t(rng_.below(32));
    const uint32_t together = uint32_t(rng_.below(2));
    string line = to_string(route.size());
    for (const auto& r : route)
      line += " " + to_string(r.train) + " " + to_string(r.day) + " " + to_string(r.from) + " " + to_string(r.to);
    line += " " + to_string(cls) + " " + to_string(pax) + " " + to_string(windows) + " " + to_string(together);
    return line;
  }

  const World& world_;
  string scenario_;
  Rng rng_;
  uint64_t q_end_ = 0, b_end_ = 0, e_end_ = 0;
  std::vector<uint32_t> hot_;
  std::vector<std::vector<std::pair<uint32_t, uint32_t>>> at_;
  inline static constexpr int kExtras[5] = {0, 0, 0, 1, 2};
  static constexpr uint32_t masks_[4] = {1, 9, 73, 32767};
};

}  // namespace

int main(int argc, char** argv) {
  try {
    vector<string> args;
    string scenario;
    uint64_t seed = 20261018, count = 100000;
    for (int i = 1; i < argc; ++i) {
      const string arg = argv[i];
      if (arg == "--scenario" && i + 1 < argc) {
        scenario = argv[++i];
      } else if (arg == "--seed" && i + 1 < argc) {
        size_t pos = 0;
        const string text = argv[++i];
        if (text.empty() || text[0] == '-') throw runtime_error("seed must be a non-negative integer");
        seed = std::stoull(text, &pos);
        if (pos != text.size()) throw runtime_error("seed must be a non-negative integer");
      } else if (arg == "--count" && i + 1 < argc) {
        size_t pos = 0;
        const string text = argv[++i];
        if (text.empty() || text[0] == '-') throw runtime_error("count must be positive");
        count = std::stoull(text, &pos);
        if (pos != text.size()) throw runtime_error("count must be positive");
      } else if (arg.rfind("--", 0) == 0) {
        throw runtime_error("unknown option: " + arg);
      } else {
        args.push_back(arg);
      }
    }
    if (args.size() != 2 || scenario.empty())
      throw runtime_error("usage: railv2_gen WORLD OUT --scenario daily|spring|refund_wave [--seed N] [--count N]");
    if (!count) throw runtime_error("count must be positive");
    World world = load_world(args[0]);
    validate_world(world);
    ofstream out(args[1], ios::binary);
    if (!out) throw runtime_error("cannot write load file " + args[1]);
    Generator(world, scenario, seed).write(out, count);
    if (!out) throw runtime_error("error writing load file " + args[1]);
  } catch (const exception& error) {
    cerr << "railv2_gen: " << error.what() << '\n';
    return 1;
  }
  return 0;
}
