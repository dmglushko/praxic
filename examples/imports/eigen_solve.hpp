#pragma once
#include <Eigen/Dense>
#include <stdexcept>

inline Eigen::VectorXd solve(const Eigen::MatrixXd& A, const Eigen::VectorXd& b) {
    const auto factor = A.fullPivLu();
    if (!factor.isInvertible()) throw std::invalid_argument("Singular matrix");
    return factor.solve(b);
}
