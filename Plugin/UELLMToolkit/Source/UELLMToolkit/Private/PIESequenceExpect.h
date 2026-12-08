// Copyright Natali Caggiano. All Rights Reserved.

#pragma once

#include "CoreMinimal.h"

class APlayerController;

/**
 * A single point-in-time sample of pawn/controller metrics, captured by a "mark" step
 * and re-sampled by a subsequent "expect" step to compute a delta.
 *
 * Deliberately sources only APlayerController / APawn base-class state (actor transform,
 * control rotation) — no dependency on the Mover plugin, GameplayAbilities, or any
 * project-specific movement component. This must remain sample-able for any pawn.
 */
struct FPIEMetricSample
{
	bool bHasController = false;
	bool bHasPawn = false;
	FVector PawnPos = FVector::ZeroVector;
	FRotator PawnRot = FRotator::ZeroRotator;
	FRotator ControlRot = FRotator::ZeroRotator;
};

/** Result of evaluating one "expect" step against a previously recorded "mark". */
struct FPIEAssertionResult
{
	FString Label;
	FString Metric;
	FString Op;
	float Threshold = 0.f;
	float Measured = 0.f;
	bool bPassed = false;
	FString Message;
};

/**
 * Pure, PIE-independent assertion logic for PIESequenceRunner's mark/expect step types.
 * Kept out of PIESequenceRunner.cpp (already 1600+ lines) per the repo's 500-line-per-file rule.
 *
 * SampleMetrics() is the only function here that touches live UWorld/APlayerController state;
 * everything else operates on plain FPIEMetricSample data and is unit-testable without PIE.
 */
namespace PIESequenceExpect
{
	/** Samples pawn_pos/pawn_rot/control_rot from the given PlayerController and its current pawn. */
	FPIEMetricSample SampleMetrics(APlayerController* PC);

	/**
	 * Computes the scalar "measured" delta for a metric between two samples.
	 * Returns a negative sentinel (-1.f) if Metric is not one of the supported names.
	 * Supported metrics: pawn_pos, pawn_pos_z, pawn_rot, control_rot.
	 */
	float ComputeMeasured(const FString& Metric, const FPIEMetricSample& From, const FPIEMetricSample& Current);

	/**
	 * Evaluates a comparison op against a measured value and threshold.
	 * Supported ops: delta_gt, delta_lt, unchanged, changed.
	 */
	bool EvaluateOp(const FString& Op, float Measured, float Threshold);

	/**
	 * Full evaluation for one expect step.
	 *
	 * bFromMarkFound must be false when the referenced mark was never recorded — that path
	 * always produces a FAILED assertion with a clear message. It must never silently skip,
	 * since a silently-skipped assertion is exactly the "reports success while measuring
	 * nothing" failure mode this guardrail exists to prevent.
	 */
	FPIEAssertionResult EvaluateExpectStep(
		const FString& Label,
		const FString& Metric,
		const FString& Op,
		float Threshold,
		const FString& FromMarkName,
		bool bFromMarkFound,
		const FPIEMetricSample& FromSample,
		const FPIEMetricSample& CurrentSample);

	/**
	 * Rolls a set of assertion results up into a single verdict string:
	 * "unverified" if Assertions is empty (nothing was asserted — must never read as "pass"),
	 * "pass" if every assertion passed, "fail" if at least one failed.
	 *
	 * Single source of truth for this rule — both FPIESequenceRunner::GetStatus() and
	 * WriteManifest() call this rather than re-deriving it, so the "zero expect steps means
	 * unverified" guarantee can't drift between the two call sites.
	 */
	FString ComputeVerdict(const TArray<FPIEAssertionResult>& Assertions);
}
