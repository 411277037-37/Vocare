"""Small dependency-free disjoint LinUCB implementation."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .schemas import ArmState, StrategyAction


DEFAULT_ALPHA = 0.7


@dataclass(frozen=True, slots=True)
class ScoredAction:
    action: StrategyAction
    score: float
    exploitation: float
    exploration: float


def identity_matrix(dimension: int) -> tuple[tuple[float, ...], ...]:
    if dimension < 1:
        raise ValueError("dimension must be positive")
    return tuple(
        tuple(1.0 if row == column else 0.0 for column in range(dimension))
        for row in range(dimension)
    )


def pad_model(
    matrix: tuple[tuple[float, ...], ...],
    vector: tuple[float, ...],
    dimension: int,
) -> tuple[tuple[tuple[float, ...], ...], tuple[float, ...]]:
    """Extend an arm trained with fewer features: the new features start untrained (identity block, zero b).

    Equivalent to having had those features at 0 for every earlier update, so earlier learning is kept as is.
    """
    size = len(vector)
    if size > dimension:
        raise ValueError("model has more dimensions than the current features")
    if size == dimension:
        return matrix, vector
    padded = tuple(
        tuple(
            (matrix[row][column] if row < size and column < size else (1.0 if row == column else 0.0))
            for column in range(dimension)
        )
        for row in range(dimension)
    )
    return padded, (*vector, *(0.0 for _ in range(dimension - size)))


def solve_linear_system(
    matrix: tuple[tuple[float, ...], ...],
    vector: tuple[float, ...],
) -> tuple[float, ...]:
    """Solve Ax=b with pivoted Gauss-Jordan elimination for the tiny SPD matrices."""
    size = len(vector)
    if len(matrix) != size or any(len(row) != size for row in matrix):
        raise ValueError("matrix and vector dimensions do not match")
    augmented = [list(map(float, row)) + [float(vector[index])] for index, row in enumerate(matrix)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) < 1e-12:
            raise ValueError("LinUCB matrix is singular")
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row in range(size):
            if row == column:
                continue
            factor = augmented[row][column]
            if factor == 0.0:
                continue
            augmented[row] = [
                current - factor * pivot_value
                for current, pivot_value in zip(
                    augmented[row], augmented[column], strict=True
                )
            ]
    return tuple(row[-1] for row in augmented)


def dot(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    if len(left) != len(right):
        raise ValueError("vector dimensions do not match")
    return sum(a * b for a, b in zip(left, right, strict=True))


class LinUCB:
    def __init__(self, *, alpha: float = DEFAULT_ALPHA) -> None:
        if alpha < 0:
            raise ValueError("alpha cannot be negative")
        self.alpha = float(alpha)

    def score(self, arm: ArmState, context: tuple[float, ...]) -> ScoredAction:
        if len(context) != len(arm.b_vector):
            raise ValueError("context and model dimensions do not match")
        theta = solve_linear_system(arm.a_matrix, arm.b_vector)
        inverse_times_context = solve_linear_system(arm.a_matrix, context)
        exploitation = dot(theta, context)
        uncertainty = math.sqrt(max(0.0, dot(context, inverse_times_context)))
        exploration = self.alpha * uncertainty
        return ScoredAction(
            action=arm.action,
            score=exploitation + exploration,
            exploitation=exploitation,
            exploration=exploration,
        )

    def score_all(self, arms: list[ArmState], context: tuple[float, ...]) -> list[ScoredAction]:
        """Every arm's score, in the given order (for the decision trace and the shadow model)."""
        return [self.score(arm, context) for arm in arms]

    def select(
        self,
        arms: list[ArmState],
        context: tuple[float, ...],
    ) -> ScoredAction:
        if not arms:
            raise ValueError("at least one eligible action is required")
        # max() keeps the first action on exact ties, giving deterministic tests.
        return max((self.score(arm, context) for arm in arms), key=lambda item: item.score)


def update_arm(
    arm: ArmState,
    context: tuple[float, ...],
    reward: int,
) -> ArmState:
    if reward not in {-1, 0, 1}:
        raise ValueError("reward must be -1, 0, or 1")
    if len(context) != len(arm.b_vector):
        raise ValueError("context and model dimensions do not match")
    matrix = tuple(
        tuple(
            arm.a_matrix[row][column] + context[row] * context[column]
            for column in range(len(context))
        )
        for row in range(len(context))
    )
    vector = tuple(
        arm.b_vector[index] + reward * context[index]
        for index in range(len(context))
    )
    return ArmState(
        action=arm.action,
        a_matrix=matrix,
        b_vector=vector,
        pull_count=arm.pull_count + 1,
        reward_sum=arm.reward_sum + reward,
    )
