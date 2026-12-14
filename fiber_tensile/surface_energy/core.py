"""表面能计算方法（纯计算层，仅依赖 numpy）。

四种方法（方法注册表 METHODS 为单一事实来源）：

- OWRK 双液法：γ_L(1+cosθ) = 2(√(γ_S^d·γ_L^d) + √(γ_S^p·γ_L^p))
  对 √γ_S^d、√γ_S^p 做最小二乘（≥2 种液体），平方得色散/极性分量。
- Wu 调和平均法：γ_L(1+cosθ) = 4γ_S^d·γ_L^d/(γ_S^d+γ_L^d) + 4γ_S^p·γ_L^p/(γ_S^p+γ_L^p)
  以 OWRK 解为初值做 Gauss-Newton 迭代；界面能按调和平均公式计算。
- Fowkes 法：单液体 γ_S^d = [γ_L(1+cosθ)]²/(4γ_L^d)，仅色散分量。
- Zisman 法：cosθ 对 γ_L 线性回归，外推 cosθ=1 得临界表面张力 γ_c。

单位：mN/m；接触角为度（0–180）。每种方法生成 steps（计算过程），供界面与报告展示。
"""

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

METHOD_OWRK = "owrk"
METHOD_WU = "wu"
METHOD_FOWKES = "fowkes"
METHOD_ZISMAN = "zisman"

_MAX_ITER = 60
_STEP_TOL = 1e-12

# 粘附功公式（各方法通用）
_EQ_WA = "粘附功：W_A = γ_L·(1 + cosθ)"


@dataclass
class LiquidPoint:
    """一种测试液体及其在样品表面的接触角。"""

    liquid_name: str
    gamma_total: float          # 液体总表面张力 mN/m
    angle_deg: float            # 接触角（度）
    gamma_d: float | None = None   # 色散分量（Zisman 不需要）
    gamma_p: float | None = None   # 极性分量（Zisman 不需要）


@dataclass
class SurfaceEnergyResult:
    """表面能计算结果（不同方法填充不同字段）。"""

    method: str
    gamma_d: float | None = None       # 色散分量 mN/m
    gamma_p: float | None = None       # 极性分量 mN/m
    gamma_total: float | None = None   # 总表面能 mN/m
    gamma_c: float | None = None       # Zisman 临界表面张力 mN/m
    r2: float | None = None
    per_liquid: list | None = None     # [(液体名, 界面能 γ_SL, 粘附功 W_A)]
    steps: list = field(default_factory=list)   # 计算过程（界面与报告展示）


@dataclass(frozen=True)
class MethodSpec:
    """一种表面能计算方法的完整规格。"""

    key: str
    label: str
    min_points: int
    max_points: int | None       # None 不限；fowkes 固定 1
    needs_gamma_d: bool
    needs_gamma_p: bool
    hint: str
    equations: str               # 方法公式（界面展示）
    compute: Callable            # compute(list[LiquidPoint]) -> SurfaceEnergyResult


def _check_angle(points) -> None:
    for p in points:
        if not math.isfinite(p.angle_deg) or not 0.0 < p.angle_deg < 180.0:
            raise ValueError(f"接触角必须为 0–180° 之间的数值（液体「{p.liquid_name}」θ={p.angle_deg}）")
        if not math.isfinite(p.gamma_total) or p.gamma_total <= 0:
            raise ValueError(f"液体表面张力必须为正数（液体「{p.liquid_name}」γ={p.gamma_total}）")


def _check_components(points) -> None:
    for p in points:
        for name, v in (("γ^d", p.gamma_d), ("γ^p", p.gamma_p)):
            if v is not None and (not math.isfinite(v) or v < 0):
                raise ValueError(f"液体「{p.liquid_name}」的 {name} 分量无效：{v}")
        if p.gamma_d is not None and p.gamma_p is not None \
                and p.gamma_d + p.gamma_p > p.gamma_total + 1e-6:
            raise ValueError(
                f"液体「{p.liquid_name}」的分量之和（{p.gamma_d + p.gamma_p:g}）"
                f"大于总表面张力（{p.gamma_total:g}）")


def _r2(observed: np.ndarray, predicted: np.ndarray) -> float | None:
    ss_res = float(np.sum((observed - predicted) ** 2))
    ss_tot = float(np.sum((observed - observed.mean()) ** 2))
    if np.ptp(observed) == 0 or ss_tot == 0:
        return None
    return 1.0 - ss_res / ss_tot


def _wa(p) -> float:
    """粘附功 W_A = γ_L(1+cosθ)。"""
    return p.gamma_total * (1.0 + math.cos(math.radians(p.angle_deg)))


def _per_liquid_geometric(points, gamma_d: float, gamma_p: float) -> list:
    """界面能（OWRK 几何平均公式）+ 粘附功。"""
    out = []
    for p in points:
        if p.gamma_d is not None and p.gamma_p is not None:
            gamma_sl = (gamma_d + gamma_p + p.gamma_total
                        - 2.0 * (math.sqrt(gamma_d * p.gamma_d)
                                 + math.sqrt(gamma_p * p.gamma_p)))
        else:
            gamma_sl = None
        out.append((p.liquid_name, gamma_sl, _wa(p)))
    return out


def _per_liquid_harmonic(points, gamma_d: float, gamma_p: float) -> list:
    """界面能（Wu 调和平均公式）+ 粘附功。"""
    out = []
    for p in points:
        if p.gamma_d is not None and p.gamma_p is not None:
            term_d = 4.0 * gamma_d * p.gamma_d / (gamma_d + p.gamma_d) \
                if gamma_d + p.gamma_d > 0 else 0.0
            term_p = 4.0 * gamma_p * p.gamma_p / (gamma_p + p.gamma_p) \
                if gamma_p + p.gamma_p > 0 else 0.0
            gamma_sl = gamma_d + gamma_p + p.gamma_total - term_d - term_p
        else:
            gamma_sl = None
        out.append((p.liquid_name, gamma_sl, _wa(p)))
    return out


def _steps_per_liquid(points, per_liquid) -> list:
    lines = []
    for p, (_, gamma_sl, wa) in zip(points, per_liquid):
        if gamma_sl is not None:
            lines.append(f"   {p.liquid_name}：界面能 γ_SL = {gamma_sl:.2f} mN/m，"
                         f"粘附功 W_A = {wa:.2f} mN/m")
        else:
            lines.append(f"   {p.liquid_name}：粘附功 W_A = {wa:.2f} mN/m")
    return lines


# ---------- OWRK 双液法 ----------

def compute_owrk(points: list) -> SurfaceEnergyResult:
    for p in points:
        if p.gamma_d is None or p.gamma_p is None:
            raise ValueError(f"OWRK 法需要液体的 γ^d 与 γ^p 分量（液体「{p.liquid_name}」缺失）")
    n = len(points)
    a = np.zeros((n, 2))
    c = np.zeros(n)
    steps = [f"计算过程（OWRK 双液法，{n} 种液体）",
             "① 每个液体算一个数：液体表面张力 × (1 + cos接触角)："]
    for i, p in enumerate(points):
        a[i] = (2.0 * math.sqrt(p.gamma_d), 2.0 * math.sqrt(p.gamma_p))
        c[i] = p.gamma_total * (1.0 + math.cos(math.radians(p.angle_deg)))
        steps.append(f"   {p.liquid_name}：{p.gamma_total:g} × (1+cos{p.angle_deg:g}°) "
                     f"= {c[i]:.4f}")
    steps.append("② 方程组（每液体一行，两个未知数 √γ_S^d、√γ_S^p，系数为 "
                 "2×√γ_L^d 与 2×√γ_L^p），最小二乘求解：")
    steps.append("   系数表 = " + str([[round(v, 4) for v in row] for row in a.tolist()])
                 + "，右侧值 = " + str([round(v, 4) for v in c.tolist()]))
    x, _, rank, _ = np.linalg.lstsq(a, c, rcond=None)
    if rank < 2:
        raise ValueError("OWRK 无法独立确定两个分量，请选用极性比例不同的液体")
    xd, xp = float(x[0]), float(x[1])
    steps.append(f"③ 解得 √γ_S^d = {xd:.4f}，√γ_S^p = {xp:.4f}")
    if xd < 0 or xp < 0:
        steps.append("   出现负的平方根 → 所选液体组合不适用 OWRK 法")
        raise ValueError(
            "出现负的平方根，所选液体组合不适用 OWRK 法"
            "（建议极性 + 非极性液体搭配，如 水 + 二碘甲烷）")
    gamma_d, gamma_p = xd ** 2, xp ** 2
    steps.append(f"④ 平方还原：γ_S^d = {gamma_d:.2f} mN/m，γ_S^p = {gamma_p:.2f} mN/m")
    steps.append(f"⑤ 总表面能：γ_S = γ_S^d + γ_S^p = {gamma_d + gamma_p:.2f} mN/m")
    r2 = _r2(c, a @ x)
    steps.append(f"⑥ 拟合优度 R² = {r2:.4f}" if r2 is not None else "⑥ 观测值无变化，R² 未定义")
    per = _per_liquid_geometric(points, gamma_d, gamma_p)
    steps.append("⑦ 各液体的界面能与粘附功（γ_SL = γ_S + γ_L − 2×√(γ_S^d×γ_L^d) "
                 "− 2×√(γ_S^p×γ_L^p)，W_A = γ_L×(1+cosθ)）：")
    steps += _steps_per_liquid(points, per)
    return SurfaceEnergyResult(
        method=METHOD_OWRK, gamma_d=gamma_d, gamma_p=gamma_p,
        gamma_total=gamma_d + gamma_p, r2=r2, per_liquid=per, steps=steps)


# ---------- Wu 调和平均法 ----------

def compute_wu(points: list) -> SurfaceEnergyResult:
    for p in points:
        if p.gamma_d is None or p.gamma_p is None:
            raise ValueError(f"Wu 法需要液体的 γ^d 与 γ^p 分量（液体「{p.liquid_name}」缺失）")
    try:
        seed = compute_owrk(points)   # OWRK 解作迭代初值
        seed_vals = (seed.gamma_d, seed.gamma_p)
        seed_line = (f"① 以 OWRK 解为迭代初值：γ_S^d = {seed.gamma_d:.4f}，"
                     f"γ_S^p = {seed.gamma_p:.4f}")
    except ValueError:
        # OWRK 无正解时调和方程组仍可能有正解：用 γ^p=0 液体的单方程
        # 闭式解 4gd·γd/(gd+γd)=c → gd = c·γd/(4γd−c) 作 γ_S^d 初值
        seed = None
        gd_guess = 1.0
        for p in points:
            if p.gamma_p == 0.0:
                c_i = p.gamma_total * (1.0 + math.cos(math.radians(p.angle_deg)))
                if c_i < 4.0 * p.gamma_d:
                    gd_guess = max(c_i * p.gamma_d / (4.0 * p.gamma_d - c_i), 0.01)
                break
        seed_vals = (gd_guess, 1.0)
        seed_line = (f"① OWRK 无正解，改用启发式初值：γ_S^d = {gd_guess:.4f}，"
                     "γ_S^p = 1.0")
    steps = [f"计算过程（Wu 调和平均法，{len(points)} 种液体）",
             "调和平均方程组（每液体一个方程）：γ_L×(1+cosθ) "
             "= 4×⟨γ_S^d×γ_L^d|γ_S^d+γ_L^d⟩ + 4×⟨γ_S^p×γ_L^p|γ_S^p+γ_L^p⟩",
             seed_line]

    def term(v, lv):
        # 任一分量为 0 时该项为 0（避免 0/0）
        return 0.0 if v <= 0 or lv <= 0 else 4.0 * v * lv / (v + lv)

    def target(gd, gp):
        return [p.gamma_total * (1.0 + math.cos(math.radians(p.angle_deg)))
                - term(gd, p.gamma_d) - term(gp, p.gamma_p) for p in points]

    def solve_1d(fn, name, start=1.0):
        # 单变量 Gauss-Newton：最小化残差平方和
        v = start
        iters = 0
        for iters in range(1, _MAX_ITER + 1):
            f = np.asarray(fn(v), dtype=float)
            h = 1e-6
            d = (np.asarray(fn(v + h), dtype=float) - f) / h
            g = float(np.dot(f, d))
            dd = float(np.dot(d, d))
            if dd < 1e-14:
                raise ValueError("Wu 法导数过小，无法确定参数")
            step = -g / dd
            v += step
            if abs(step) < _STEP_TOL:
                break
        else:
            raise ValueError("Wu 法一维求解未收敛，请检查液体组合")
        steps.append(f"② {name} 一维 Gauss-Newton 迭代 {iters} 次")
        return max(v, 0.0)

    has_d = any(p.gamma_d > 0 for p in points)
    has_p = any(p.gamma_p > 0 for p in points)
    if not has_d and not has_p:
        raise ValueError("液体分量数据无效，无法用 Wu 法计算")
    if has_d and not has_p:
        gd = solve_1d(lambda gd: np.array(target(gd, 0.0)), "γ_S^d",
                      start=seed_vals[0])
        gp = 0.0
    elif has_p and not has_d:
        gd = 0.0
        gp = solve_1d(lambda gp: np.array(target(0.0, gp)), "γ_S^p",
                      start=seed_vals[1])
    else:
        # 2 维 Gauss-Newton（解析 Jacobian + 步长阻尼防穿越负象限）
        v = np.array([max(seed_vals[0], 1e-6), max(seed_vals[1], 1e-6)])
        iters = 0
        converged = False
        step_norm = float("nan")
        for iters in range(1, _MAX_ITER + 1):
            f = np.array(target(v[0], v[1]))
            # 对 -4vL/(v+L) 求导，避免差分误差导致步长无法收敛。
            jac = np.array([[-4 * (p.gamma_d / (v[0] + p.gamma_d)) ** 2,
                             -4 * (p.gamma_p / (v[1] + p.gamma_p)) ** 2]
                            for p in points])
            step, _, rank, _ = np.linalg.lstsq(jac, -f, rcond=None)
            if rank < 2:
                raise ValueError("Wu 法无法独立确定两个分量，请调整液体组合")
            alpha = 1.0
            v_new = v + step
            for _ in range(12):
                if v_new[0] > 0 and v_new[1] > 0:
                    break
                alpha *= 0.5
                v_new = v + alpha * step
            if not (v_new[0] > 0 and v_new[1] > 0):
                raise ValueError("Wu 法迭代出现负值，所选液体组合不适用（可换用 OWRK 法）")
            v = v_new
            step_norm = float(np.linalg.norm(alpha * step))
            if step_norm < _STEP_TOL:
                converged = True
                break
        gd, gp = float(v[0]), float(v[1])
        if converged:
            steps.append(f"② 二维 Gauss-Newton 迭代 {iters} 次收敛（步长 < {_STEP_TOL:g}）")
        else:
            raise ValueError(f"Wu 法迭代 {iters} 次未收敛，末次步长 {step_norm:.2e}")

    residual = np.abs(np.asarray(target(gd, gp)))
    c = np.array([p.gamma_total * (1.0 + math.cos(math.radians(p.angle_deg)))
                  for p in points])
    if np.max(residual) > 0.5 * np.max(np.abs(c)):
        raise ValueError(
            f"拟合残差过大（最大 {np.max(residual):.3f} > 阈值 "
            f"{0.5 * np.max(np.abs(c)):.3f}），数据一致性差，请检查数据或换用 OWRK 法")
    gamma_d, gamma_p = max(gd, 0.0), max(gp, 0.0)
    steps.append(f"③ 收敛解：γ_S^d = {gamma_d:.4f}，γ_S^p = {gamma_p:.4f}")
    steps.append(f"④ 最大残差 = {np.max(residual):.3e}"
                 f"（收敛判定阈值 0.5×最大右侧值 = {0.5 * np.max(np.abs(c)):.4f}，通过）")
    steps.append(f"⑤ 总表面能：γ_S = γ_S^d + γ_S^p = {gamma_d + gamma_p:.2f} mN/m")
    c_pred = c - np.array(target(gamma_d, gamma_p))
    r2 = _r2(c, c_pred)
    steps.append(f"⑥ 拟合优度 R² = {r2:.4f}" if r2 is not None else "⑥ 观测值无变化，R² 未定义")
    per = _per_liquid_harmonic(points, gamma_d, gamma_p)
    steps.append("⑦ 各液体的界面能与粘附功（γ_SL = γ_S + γ_L "
                 "− 4×⟨γ_S^d×γ_L^d|γ_S^d+γ_L^d⟩ − 4×⟨γ_S^p×γ_L^p|γ_S^p+γ_L^p⟩，"
                 "W_A = γ_L×(1+cosθ)）：")
    steps += _steps_per_liquid(points, per)
    return SurfaceEnergyResult(
        method=METHOD_WU, gamma_d=gamma_d, gamma_p=gamma_p,
        gamma_total=gamma_d + gamma_p, r2=r2, per_liquid=per, steps=steps)


# ---------- Fowkes 法 ----------

def compute_fowkes(points: list) -> SurfaceEnergyResult:
    if len(points) != 1:
        raise ValueError(f"Fowkes 法需要恰好 1 种液体（当前 {len(points)} 种）")
    p = points[0]
    if p.gamma_d is None or p.gamma_d <= 0:
        raise ValueError(f"Fowkes 法需要液体正的 γ^d 分量（液体「{p.liquid_name}」"
                         f"γ^d={p.gamma_d}）")
    wa = _wa(p)
    steps = ["计算过程（Fowkes 法）",
             "公式：γ_S^d = ⟨[γ_L×(1+cosθ)]²|4×γ_L^d⟩",
             f"① γ_L×(1+cosθ) = {p.gamma_total:g}×(1+cos{p.angle_deg:g}°)"
             f" = {wa:.4f}",
             f"② γ_S^d = ⟨{wa:.4f}²|4×{p.gamma_d:g}⟩ = "
             f"{wa ** 2 / (4.0 * p.gamma_d):.4f} mN/m",
             f"③ 总表面能：γ_S ≈ γ_S^d = {wa ** 2 / (4.0 * p.gamma_d):.2f} mN/m"
             "（Fowkes 法仅计算色散分量）"]
    gamma_d = wa ** 2 / (4.0 * p.gamma_d)
    # 界面能（几何平均，极性分量为 0）：γ_SL = γ_S^d + γ_L − 2√(γ_S^d·γ_L^d)
    gamma_sl = gamma_d + p.gamma_total - 2.0 * math.sqrt(gamma_d * p.gamma_d)
    per = [(p.liquid_name, gamma_sl, wa)]
    steps += _steps_per_liquid(points, per)
    return SurfaceEnergyResult(
        method=METHOD_FOWKES, gamma_d=gamma_d, gamma_p=None, gamma_total=gamma_d,
        r2=None, per_liquid=per, steps=steps)


# ---------- Zisman 法 ----------

def compute_zisman(points: list) -> SurfaceEnergyResult:
    x = np.array([p.gamma_total for p in points])
    y = np.array([math.cos(math.radians(p.angle_deg)) for p in points])
    if np.ptp(x) <= np.finfo(float).eps * max(abs(x)) * len(x):
        raise ValueError("Zisman 法要求至少两种不同的表面张力")
    slope, intercept = np.polyfit(x, y, 1)
    steps = [f"计算过程（Zisman 法，{len(points)} 个数据点）",
             "① 每个液体一个数据点（γ_L, cosθ）："]
    for p, yi in zip(points, y):
        steps.append(f"   {p.liquid_name}：γ_L = {p.gamma_total:g}，"
                     f"θ = {p.angle_deg:g}° → cosθ = {yi:.4f}")
    steps.append(f"② 直线拟合：cosθ = {slope:.4f} × γ_L "
                 + ("+" if intercept >= 0 else "−") + f" {abs(intercept):.4f}")
    if abs(slope) < 1e-12:
        steps.append("   斜率接近 0 → 无法外推")
        raise ValueError("拟合斜率接近 0，无法外推临界表面张力（请检查接触角数据）")
    gamma_c = (1.0 - intercept) / slope
    if gamma_c <= 0:
        raise ValueError(
            f"外推得到的临界表面张力为负（γ_c = {gamma_c:.2f} mN/m），"
            "数据不合理，请检查接触角数据")
    b_part = f"(−{abs(intercept):.4f})" if intercept < 0 else f"{intercept:.4f}"
    steps.append(f"③ 临界表面张力：γ_c = ⟨1 − {b_part}|{slope:.4f}⟩ "
                 f"= {gamma_c:.2f} mN/m")
    r2 = float(np.corrcoef(x, y)[0, 1] ** 2)
    steps.append(f"④ 拟合优度 R² = {r2:.4f}")
    per_liquid = [(p.liquid_name, None, _wa(p)) for p in points]
    steps.append("⑤ 各液体粘附功（W_A = γ_L×(1+cosθ)）：")
    steps += [f"   {p.liquid_name}：W_A = {_wa(p):.2f} mN/m" for p in points]
    return SurfaceEnergyResult(
        method=METHOD_ZISMAN, gamma_c=gamma_c, r2=r2, per_liquid=per_liquid,
        steps=steps)


# ---------- 方法注册表与分发 ----------

METHODS: dict[str, MethodSpec] = {
    METHOD_OWRK: MethodSpec(
        key=METHOD_OWRK, label="OWRK 双液法", min_points=2, max_points=None,
        needs_gamma_d=True, needs_gamma_p=True,
        hint="需 ≥2 种液体，建议极性 + 非极性搭配（如 水 + 二碘甲烷）",
        equations=("γ_L×(1+cosθ) = 2×√(γ_S^d×γ_L^d) + 2×√(γ_S^p×γ_L^p)\n"
                   "γ_S = γ_S^d + γ_S^p\n"
                   "γ_SL = γ_S + γ_L − 2×√(γ_S^d×γ_L^d) − 2×√(γ_S^p×γ_L^p)\n"
                   "W_A = γ_L×(1+cosθ)"),
        compute=compute_owrk),
    METHOD_WU: MethodSpec(
        key=METHOD_WU, label="Wu 调和平均法", min_points=2, max_points=None,
        needs_gamma_d=True, needs_gamma_p=True,
        hint="需 ≥2 种液体，调和平均公式，适合低能表面",
        # ⟨分子|分母⟩ 记号由界面渲染为分数形式
        equations=("γ_L×(1+cosθ) = 4×⟨γ_S^d×γ_L^d|γ_S^d+γ_L^d⟩"
                   " + 4×⟨γ_S^p×γ_L^p|γ_S^p+γ_L^p⟩\n"
                   "γ_S = γ_S^d + γ_S^p\n"
                   "γ_SL = γ_S + γ_L − 4×⟨γ_S^d×γ_L^d|γ_S^d+γ_L^d⟩"
                   " − 4×⟨γ_S^p×γ_L^p|γ_S^p+γ_L^p⟩\n"
                   "W_A = γ_L×(1+cosθ)"),
        compute=compute_wu),
    METHOD_FOWKES: MethodSpec(
        key=METHOD_FOWKES, label="Fowkes 法", min_points=1, max_points=1,
        needs_gamma_d=True, needs_gamma_p=False,
        hint="仅 1 种非极性液体，只能计算色散分量",
        equations=("γ_S^d = ⟨[γ_L×(1+cosθ)]²|4×γ_L^d⟩\n"
                   "γ_S ≈ γ_S^d\n"
                   "W_A = γ_L×(1+cosθ)"),
        compute=compute_fowkes),
    METHOD_ZISMAN: MethodSpec(
        key=METHOD_ZISMAN, label="Zisman 法", min_points=2, max_points=None,
        needs_gamma_d=False, needs_gamma_p=False,
        hint="同系列液体（建议 ≥3 种），外推临界表面张力",
        equations=("cosθ = m×γ_L + b\n"
                   "γ_c = ⟨1 − b|m⟩\n"
                   "W_A = γ_L×(1+cosθ)"),
        compute=compute_zisman),
}

METHOD_LABELS = {key: spec.label for key, spec in METHODS.items()}


def get_method_spec(method: str) -> MethodSpec:
    try:
        return METHODS[method]
    except KeyError:
        raise ValueError(f"未知的表面能计算方法：{method!r}（仅支持 {tuple(METHODS)}）") from None


def compute_surface_energy(method: str, points: list) -> SurfaceEnergyResult:
    """按方法分发计算；先校验点数与角度、分量有效性。"""
    spec = get_method_spec(method)
    if len(points) < spec.min_points:
        raise ValueError(f"{spec.label}至少需要 {spec.min_points} 种液体（当前 {len(points)} 种）")
    if spec.max_points is not None and len(points) > spec.max_points:
        raise ValueError(f"{spec.label}最多允许 {spec.max_points} 种液体（当前 {len(points)} 种）")
    _check_angle(points)
    _check_components(points)
    result = spec.compute(list(points))
    if any(v is not None and not math.isfinite(v) for v in (
            result.gamma_total, result.gamma_c, result.gamma_d, result.gamma_p, result.r2)):
        raise ValueError("表面能计算结果无效，请检查输入范围和液体组合")
    return result
