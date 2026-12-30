# -*- coding: utf-8 -*-
"""纯 NumPy 数值工具：Fritsch-Carlson PCHIP 插值与带边界约束的 Levenberg-Marquardt 最小二乘。

用于在无 SciPy 依赖的 OpenVSP 内置 Python 环境中无缝驱动翼型几何插值与 PARSEC-10 拟合。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np


class PchipInterpolator:
    """单调保形分段三次 Hermite 插值（Fritsch-Carlson 算法，与 SciPy 接口兼容）。"""

    def __init__(self, x, y) -> None:
        xa = np.asarray(x, dtype=float).ravel()
        ya = np.asarray(y, dtype=float).ravel()
        if xa.size != ya.size:
            raise ValueError("PchipInterpolator 需要长度一致且不少于 2 点的 x/y 数组")
        finite = np.isfinite(xa) & np.isfinite(ya)
        xa = xa[finite]
        ya = ya[finite]
        if xa.size < 2:
            raise ValueError("PchipInterpolator 需要长度一致且不少于 2 点的有限 x/y 数组")
        if np.any(np.diff(xa) <= 0.0):
            order = np.argsort(xa)
            xa = xa[order]
            ya = ya[order]
            keep = np.concatenate([[True], np.diff(xa) > 1e-12])
            xa, ya = xa[keep], ya[keep]
            if xa.size < 2:
                raise ValueError("PchipInterpolator 需要严格递增的 x 节点")
        self.x = xa
        self.y = ya
        self.d = self._compute_slopes(xa, ya)

    @staticmethod
    def _compute_slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        n = x.size
        hk = np.diff(x)
        mk = np.diff(y) / hk
        if n == 2:
            return np.array([mk[0], mk[0]], dtype=float)

        d = np.zeros(n, dtype=float)
        # 内部节点：加权调和平均（Fritsch-Butland 1984）
        same_sign = (mk[:-1] * mk[1:]) > 0.0
        if np.any(same_sign):
            w1 = 2.0 * hk[1:] + hk[:-1]
            w2 = hk[1:] + 2.0 * hk[:-1]
            idx = np.where(same_sign)[0]
            d[idx + 1] = (w1[idx] + w2[idx]) / (
                w1[idx] / mk[idx] + w2[idx] / mk[idx + 1]
            )

        # 端点单侧三点公式 + 保形限幅
        def _edge_slope(h0: float, h1: float, m0: float, m1: float) -> float:
            slope = ((2.0 * h0 + h1) * m0 - h0 * m1) / (h0 + h1)
            if np.sign(slope) != np.sign(m0):
                return 0.0
            if (np.sign(m0) != np.sign(m1)) and (abs(slope) > abs(3.0 * m0)):
                return 3.0 * m0
            return float(slope)

        d[0] = _edge_slope(float(hk[0]), float(hk[1]), float(mk[0]), float(mk[1]))
        d[-1] = _edge_slope(float(hk[-1]), float(hk[-2]), float(mk[-1]), float(mk[-2]))
        return d

    def __call__(self, xq) -> np.ndarray:
        scalar = np.isscalar(xq)
        t_in = np.asarray(xq, dtype=float)
        orig_shape = t_in.shape
        x_eval = t_in.ravel()

        idx = np.searchsorted(self.x, x_eval, side="right") - 1
        idx = np.clip(idx, 0, self.x.size - 2)

        x0 = self.x[idx]
        x1 = self.x[idx + 1]
        h = x1 - x0
        s = (x_eval - x0) / h
        s2 = s * s
        s3 = s2 * s

        h00 = 2.0 * s3 - 3.0 * s2 + 1.0
        h10 = s3 - 2.0 * s2 + s
        h01 = -2.0 * s3 + 3.0 * s2
        h11 = s3 - s2

        out = (
            h00 * self.y[idx]
            + h10 * h * self.d[idx]
            + h01 * self.y[idx + 1]
            + h11 * h * self.d[idx + 1]
        )
        out = out.reshape(orig_shape)
        return float(out) if scalar else out


@dataclass
class LeastSquaresResult:
    x: np.ndarray
    fun: np.ndarray
    cost: float
    nfev: int
    success: bool


def bounded_least_squares(
    fun: Callable[[np.ndarray], np.ndarray],
    x0,
    bounds: tuple = (-np.inf, np.inf),
    max_nfev: int = 300,
    ftol: float = 1e-8,
    xtol: float = 1e-8,
) -> LeastSquaresResult:
    """带盒约束的阻尼 Gauss-Newton / Levenberg-Marquardt 非线性最小二乘（纯 NumPy）。"""
    x = np.asarray(x0, dtype=float).copy()
    n = x.size
    lb = np.broadcast_to(np.asarray(bounds[0], dtype=float), (n,)).copy()
    ub = np.broadcast_to(np.asarray(bounds[1], dtype=float), (n,)).copy()
    x = np.clip(x, lb, ub)

    r = np.asarray(fun(x), dtype=float).ravel()
    nfev = 1
    cost = 0.5 * float(np.dot(r, r))
    best_x = x.copy()
    best_r = r.copy()
    best_cost = cost

    lam = 1e-2
    max_nfev = max(n + 2, int(max_nfev))
    eps_rel = 1e-6
    converged = False
    if not np.isfinite(cost):
        return LeastSquaresResult(best_x, best_r, best_cost, nfev, False)

    while nfev < max_nfev:
        # 有限差分 Jacobian（沿盒内可行方向扰动）
        m = r.size
        J = np.empty((m, n), dtype=float)
        for j in range(n):
            if nfev >= max_nfev:
                break
            step = eps_rel * max(1.0, abs(x[j]))
            if np.isfinite(ub[j]) and x[j] + step > ub[j]:
                step = -step
            if np.isfinite(lb[j]) and x[j] + step < lb[j]:
                step = 0.5 * (ub[j] - lb[j]) * 1e-4
                if step == 0.0:
                    J[:, j] = 0.0
                    continue
            xp = x.copy()
            xp[j] = np.clip(x[j] + step, lb[j], ub[j])
            actual_step = xp[j] - x[j]
            if abs(actual_step) < 1e-14:
                J[:, j] = 0.0
                continue
            rp = np.asarray(fun(xp), dtype=float).ravel()
            nfev += 1
            J[:, j] = (rp - r) / actual_step

        if nfev >= max_nfev:
            break

        jtj = J.T @ J
        jtr = J.T @ r
        diag = np.maximum(np.diag(jtj), 1e-8)

        accepted = False
        for _ in range(8):
            if nfev >= max_nfev:
                break
            A = jtj + lam * np.diag(diag)
            try:
                dx = -np.linalg.solve(A, jtr)
            except np.linalg.LinAlgError:
                dx = -np.linalg.lstsq(A, jtr, rcond=None)[0]
            x_new = np.clip(x + dx, lb, ub)
            step_norm = float(np.linalg.norm(x_new - x))
            if step_norm < xtol * (1.0 + float(np.linalg.norm(x))):
                converged = True
                return LeastSquaresResult(best_x, best_r, best_cost, nfev, bool(converged and np.isfinite(best_cost)))
            r_new = np.asarray(fun(x_new), dtype=float).ravel()
            nfev += 1
            cost_new = 0.5 * float(np.dot(r_new, r_new))
            if np.isfinite(cost_new) and cost_new < cost:
                rel_impr = (cost - cost_new) / max(cost, 1e-12)
                x, r, cost = x_new, r_new, cost_new
                if cost < best_cost:
                    best_x, best_r, best_cost = x.copy(), r.copy(), cost
                lam = max(1e-7, lam * 0.35)
                accepted = True
                if rel_impr < ftol:
                    converged = True
                    return LeastSquaresResult(best_x, best_r, best_cost, nfev, bool(converged and np.isfinite(best_cost)))
                break
            lam = min(1e7, lam * 4.0)

        if not accepted:
            break

    return LeastSquaresResult(best_x, best_r, best_cost, nfev, bool(converged and np.isfinite(best_cost)))


__all__ = ["PchipInterpolator", "LeastSquaresResult", "bounded_least_squares"]
