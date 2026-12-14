// Standalone Jacobi iteration for a strictly diagonally dominant system.
// Usage: ./jacobi --system system.json --solution x.json --tol 1e-6
#include <algorithm>
#include <cmath>
#include <fstream>
#include <iostream>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>
#include <nlohmann/json.hpp>

int main(int argc, char **argv) try {
    std::map<std::string, std::string> flags;
    if (argc != 7) throw std::invalid_argument("Provide --system, --solution and --tol");
    for (int i = 1; i < argc; i += 2) flags.emplace(argv[i], argv[i + 1]);
    const double tolerance = std::stod(flags.at("--tol"));
    if (!std::isfinite(tolerance) || tolerance <= 0.) throw std::invalid_argument("Invalid tolerance");

    using Vector = std::vector<double>;
    std::ifstream input(flags.at("--system"));
    const auto data = nlohmann::json::parse(input);
    const auto A = data.at("A").get<std::vector<Vector>>();
    const auto b = data.at("b").get<Vector>();
    const auto n = b.size();
    if (A.size() != n || !n) throw std::invalid_argument("Check matrix size");
    double scale = 0.;
    for (size_t i = 0; i < n; ++i) {
        if (A[i].size() != n || !A[i][i]) throw std::invalid_argument("Check row or diagonal");
        scale = std::max(scale, std::abs(b[i]));
    }
    Vector x(n), next(n);
    for (int step = 0; step < 1000; ++step) {
        double largest = 0.;
        for (size_t i = 0; i < n; ++i) {
            double residual = b[i];
            for (size_t j = 0; j < n; ++j) residual -= A[i][j] * x[j];
            if (!std::isfinite(residual)) throw std::runtime_error("Diverged");
            largest = std::max(largest, std::abs(residual));
            next[i] = x[i] + residual / A[i][i];
        }
        if (largest <= tolerance * scale) {
            std::ofstream out(flags.at("--solution"));
            out.exceptions(std::ios::failbit | std::ios::badbit);
            out << nlohmann::json(x) << '\n';
            return 0;
        }
        x.swap(next);
    }
    throw std::runtime_error("No convergence in 1000 iterations");
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
