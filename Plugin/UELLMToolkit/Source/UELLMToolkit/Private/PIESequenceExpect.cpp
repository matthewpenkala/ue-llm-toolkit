// Copyright Natali Caggiano. All Rights Reserved.

#include "PIESequenceExpect.h"
#include "GameFramework/PlayerController.h"
#include "GameFramework/Pawn.h"

namespace
{
	// Below this angular/positional delta, two samples are considered "unchanged".
	constexpr float UnchangedEpsilon = 0.01f;

	float AngularDeltaDegrees(const FRotator& A, const FRotator& B)
	{
		const float DeltaPitch = FMath::FindDeltaAngleDegrees(A.Pitch, B.Pitch);
		const float DeltaYaw = FMath::FindDeltaAngleDegrees(A.Yaw, B.Yaw);
		const float DeltaRoll = FMath::FindDeltaAngleDegrees(A.Roll, B.Roll);
		return FMath::Sqrt(DeltaPitch * DeltaPitch + DeltaYaw * DeltaYaw + DeltaRoll * DeltaRoll);
	}

	bool IsKnownMetric(const FString& Metric)
	{
		return Metric == TEXT("pawn_pos")
			|| Metric == TEXT("pawn_pos_z")
			|| Metric == TEXT("pawn_rot")
			|| Metric == TEXT("control_rot");
	}

	bool IsKnownOp(const FString& Op)
	{
		return Op == TEXT("delta_gt")
			|| Op == TEXT("delta_lt")
			|| Op == TEXT("unchanged")
			|| Op == TEXT("changed");
	}
}

FPIEMetricSample PIESequenceExpect::SampleMetrics(APlayerController* PC)
{
	FPIEMetricSample Sample;
	if (!PC)
	{
		return Sample;
	}

	Sample.bHasController = true;
	Sample.ControlRot = PC->GetControlRotation();

	if (APawn* Pawn = PC->GetPawn())
	{
		Sample.bHasPawn = true;
		Sample.PawnPos = Pawn->GetActorLocation();
		Sample.PawnRot = Pawn->GetActorRotation();
	}

	return Sample;
}

float PIESequenceExpect::ComputeMeasured(const FString& Metric, const FPIEMetricSample& From, const FPIEMetricSample& Current)
{
	if (Metric == TEXT("pawn_pos"))
	{
		return FVector::Distance(From.PawnPos, Current.PawnPos);
	}
	if (Metric == TEXT("pawn_pos_z"))
	{
		return FMath::Abs(Current.PawnPos.Z - From.PawnPos.Z);
	}
	if (Metric == TEXT("pawn_rot"))
	{
		return AngularDeltaDegrees(From.PawnRot, Current.PawnRot);
	}
	if (Metric == TEXT("control_rot"))
	{
		return AngularDeltaDegrees(From.ControlRot, Current.ControlRot);
	}

	return -1.f;
}

bool PIESequenceExpect::EvaluateOp(const FString& Op, float Measured, float Threshold)
{
	if (Op == TEXT("delta_gt"))
	{
		return Measured > Threshold;
	}
	if (Op == TEXT("delta_lt"))
	{
		return Measured < Threshold;
	}
	if (Op == TEXT("unchanged"))
	{
		return Measured <= FMath::Max(Threshold, UnchangedEpsilon);
	}
	if (Op == TEXT("changed"))
	{
		return Measured > FMath::Max(Threshold, UnchangedEpsilon);
	}

	return false;
}

FPIEAssertionResult PIESequenceExpect::EvaluateExpectStep(
	const FString& Label,
	const FString& Metric,
	const FString& Op,
	float Threshold,
	const FString& FromMarkName,
	bool bFromMarkFound,
	const FPIEMetricSample& FromSample,
	const FPIEMetricSample& CurrentSample)
{
	FPIEAssertionResult Result;
	Result.Label = Label;
	Result.Metric = Metric;
	Result.Op = Op;
	Result.Threshold = Threshold;
	Result.Measured = 0.f;
	Result.bPassed = false;

	// A never-recorded mark must FAIL, never silently skip — that silent-skip is the exact
	// "reports success while measuring nothing" bug this guardrail exists to catch.
	if (!bFromMarkFound)
	{
		Result.Message = FString::Printf(
			TEXT("expect '%s' FAILED: mark '%s' was never recorded"),
			*Label, *FromMarkName);
		return Result;
	}

	if (!IsKnownMetric(Metric))
	{
		Result.Message = FString::Printf(
			TEXT("expect '%s' FAILED: unknown metric '%s' (expected pawn_pos, pawn_pos_z, pawn_rot, or control_rot)"),
			*Label, *Metric);
		return Result;
	}

	if (!IsKnownOp(Op))
	{
		Result.Message = FString::Printf(
			TEXT("expect '%s' FAILED: unknown op '%s' (expected delta_gt, delta_lt, unchanged, or changed)"),
			*Label, *Op);
		return Result;
	}

	const bool bHasRequiredState = Metric == TEXT("control_rot")
		? FromSample.bHasController && CurrentSample.bHasController
		: FromSample.bHasPawn && CurrentSample.bHasPawn;
	if (!bHasRequiredState)
	{
		Result.Message = FString::Printf(
			TEXT("expect '%s' FAILED: metric '%s' was unavailable at one or both samples"), *Label, *Metric);
		return Result;
	}

	const float Measured = ComputeMeasured(Metric, FromSample, CurrentSample);
	Result.Measured = Measured;
	Result.bPassed = EvaluateOp(Op, Measured, Threshold);

	Result.Message = FString::Printf(
		TEXT("expect '%s' %s: %s %s %.3f (measured %.3f, from '%s')"),
		*Label, Result.bPassed ? TEXT("passed") : TEXT("FAILED"),
		*Metric, *Op, Threshold, Measured, *FromMarkName);

	return Result;
}

FString PIESequenceExpect::ComputeVerdict(const TArray<FPIEAssertionResult>& Assertions)
{
	if (Assertions.Num() == 0)
	{
		return TEXT("unverified");
	}

	for (const FPIEAssertionResult& A : Assertions)
	{
		if (!A.bPassed)
		{
			return TEXT("fail");
		}
	}

	return TEXT("pass");
}
