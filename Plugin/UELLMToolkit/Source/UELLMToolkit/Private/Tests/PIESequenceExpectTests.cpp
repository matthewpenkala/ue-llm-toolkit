// Copyright Natali Caggiano. All Rights Reserved.

/**
 * Unit tests for PIESequenceExpect (MACH-147)
 *
 * These are pure-logic tests against synthetic FPIEMetricSample data — no PIE, no live
 * APlayerController/APawn. The one function that touches live state (SampleMetrics) is
 * exercised only with a null controller here to confirm it degrades safely; a real sampling
 * pass requires a running PIE session and is out of scope for an automation unit test.
 */

#include "CoreMinimal.h"
#include "Misc/AutomationTest.h"
#include "PIESequenceExpect.h"

#if WITH_DEV_AUTOMATION_TESTS

// ===== SampleMetrics =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_SampleMetrics_NullControllerReturnsZeroed,
	"UnrealClaude.PIESequence.Expect.SampleMetrics.NullControllerReturnsZeroed",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_SampleMetrics_NullControllerReturnsZeroed::RunTest(const FString& Parameters)
{
	FPIEMetricSample Sample = PIESequenceExpect::SampleMetrics(nullptr);

	TestEqual("PawnPos should be zero for null controller", Sample.PawnPos, FVector::ZeroVector);
	TestEqual("PawnRot should be zero for null controller", Sample.PawnRot, FRotator::ZeroRotator);
	TestEqual("ControlRot should be zero for null controller", Sample.ControlRot, FRotator::ZeroRotator);

	return true;
}

// ===== ComputeMeasured =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeMeasured_PawnPos,
	"UnrealClaude.PIESequence.Expect.ComputeMeasured.PawnPos",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeMeasured_PawnPos::RunTest(const FString& Parameters)
{
	FPIEMetricSample From;
	From.PawnPos = FVector(0.f, 0.f, 0.f);

	FPIEMetricSample Current;
	Current.PawnPos = FVector(300.f, 400.f, 0.f); // 3-4-5 triangle -> distance 500

	const float Measured = PIESequenceExpect::ComputeMeasured(TEXT("pawn_pos"), From, Current);
	TestEqual("pawn_pos should be the straight-line distance moved", Measured, 500.f, 0.01f);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeMeasured_PawnPosZ,
	"UnrealClaude.PIESequence.Expect.ComputeMeasured.PawnPosZ",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeMeasured_PawnPosZ::RunTest(const FString& Parameters)
{
	FPIEMetricSample From;
	From.PawnPos = FVector(1000.f, 1000.f, 50.f); // large XY delta must be ignored

	FPIEMetricSample Current;
	Current.PawnPos = FVector(-5000.f, 8000.f, 92.f);

	const float Measured = PIESequenceExpect::ComputeMeasured(TEXT("pawn_pos_z"), From, Current);
	TestEqual("pawn_pos_z should only look at the Z delta", Measured, 42.f, 0.01f);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeMeasured_PawnRotWraparound,
	"UnrealClaude.PIESequence.Expect.ComputeMeasured.PawnRotWraparound",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeMeasured_PawnRotWraparound::RunTest(const FString& Parameters)
{
	FPIEMetricSample From;
	From.PawnRot = FRotator(0.f, 350.f, 0.f);

	FPIEMetricSample Current;
	Current.PawnRot = FRotator(0.f, 10.f, 0.f);

	// The short way around 350 -> 10 is 20 degrees, not the naive 340 degree subtraction.
	const float Measured = PIESequenceExpect::ComputeMeasured(TEXT("pawn_rot"), From, Current);
	TestEqual("pawn_rot should take the shortest angular path across the wrap", Measured, 20.f, 0.01f);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeMeasured_ControlRot,
	"UnrealClaude.PIESequence.Expect.ComputeMeasured.ControlRot",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeMeasured_ControlRot::RunTest(const FString& Parameters)
{
	FPIEMetricSample From;
	From.ControlRot = FRotator(0.f, 0.f, 0.f);
	From.PawnRot = FRotator(0.f, 0.f, 0.f); // must not leak into control_rot's measurement

	FPIEMetricSample Current;
	Current.ControlRot = FRotator(0.f, 45.f, 0.f);
	Current.PawnRot = FRotator(0.f, 179.f, 0.f);

	const float Measured = PIESequenceExpect::ComputeMeasured(TEXT("control_rot"), From, Current);
	TestEqual("control_rot should measure the controller's rotation, not the pawn's", Measured, 45.f, 0.01f);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeMeasured_UnknownMetricSentinel,
	"UnrealClaude.PIESequence.Expect.ComputeMeasured.UnknownMetricSentinel",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeMeasured_UnknownMetricSentinel::RunTest(const FString& Parameters)
{
	const float Measured = PIESequenceExpect::ComputeMeasured(TEXT("not_a_real_metric"), FPIEMetricSample(), FPIEMetricSample());
	TestTrue("Unknown metric should return the negative sentinel", Measured < 0.f);

	return true;
}

// ===== EvaluateOp =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateOp_DeltaGtAndDeltaLt,
	"UnrealClaude.PIESequence.Expect.EvaluateOp.DeltaGtAndDeltaLt",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateOp_DeltaGtAndDeltaLt::RunTest(const FString& Parameters)
{
	TestTrue("150 delta_gt 100 should pass", PIESequenceExpect::EvaluateOp(TEXT("delta_gt"), 150.f, 100.f));
	TestFalse("50 delta_gt 100 should fail", PIESequenceExpect::EvaluateOp(TEXT("delta_gt"), 50.f, 100.f));
	TestFalse("100 delta_gt 100 should fail (strict)", PIESequenceExpect::EvaluateOp(TEXT("delta_gt"), 100.f, 100.f));

	TestTrue("5 delta_lt 10 should pass", PIESequenceExpect::EvaluateOp(TEXT("delta_lt"), 5.f, 10.f));
	TestFalse("15 delta_lt 10 should fail", PIESequenceExpect::EvaluateOp(TEXT("delta_lt"), 15.f, 10.f));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateOp_UnchangedAndChanged,
	"UnrealClaude.PIESequence.Expect.EvaluateOp.UnchangedAndChanged",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateOp_UnchangedAndChanged::RunTest(const FString& Parameters)
{
	TestTrue("~0 delta should be unchanged", PIESequenceExpect::EvaluateOp(TEXT("unchanged"), 0.0001f, 0.f));
	TestFalse("Large delta should not be unchanged", PIESequenceExpect::EvaluateOp(TEXT("unchanged"), 250.f, 0.f));

	TestTrue("Large delta should be changed", PIESequenceExpect::EvaluateOp(TEXT("changed"), 250.f, 0.f));
	TestFalse("~0 delta should not be changed", PIESequenceExpect::EvaluateOp(TEXT("changed"), 0.0001f, 0.f));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateOp_UnknownOpFails,
	"UnrealClaude.PIESequence.Expect.EvaluateOp.UnknownOpFails",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateOp_UnknownOpFails::RunTest(const FString& Parameters)
{
	TestFalse("Unrecognized op should never pass", PIESequenceExpect::EvaluateOp(TEXT("not_a_real_op"), 999.f, 0.f));
	return true;
}

// ===== EvaluateExpectStep =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateExpectStep_MissingMarkFails,
	"UnrealClaude.PIESequence.Expect.EvaluateExpectStep.MissingMarkFails",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateExpectStep_MissingMarkFails::RunTest(const FString& Parameters)
{
	// bFromMarkFound=false is the "expect referenced a mark that was never recorded" case.
	// This must FAIL, never silently skip — that's the entire point of MACH-147.
	FPIEAssertionResult Result = PIESequenceExpect::EvaluateExpectStep(
		TEXT("walk_forward_moves_pawn"), TEXT("pawn_pos"), TEXT("delta_gt"), 100.f,
		TEXT("pre_walk"), /*bFromMarkFound=*/false,
		FPIEMetricSample(), FPIEMetricSample());

	TestFalse("Missing mark must produce a failed assertion", Result.bPassed);
	TestTrue("Failure message should name the missing mark", Result.Message.Contains(TEXT("pre_walk")));
	TestTrue("Failure message should say the mark was never recorded", Result.Message.Contains(TEXT("never recorded")));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateExpectStep_UnknownMetricFails,
	"UnrealClaude.PIESequence.Expect.EvaluateExpectStep.UnknownMetricFails",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateExpectStep_UnknownMetricFails::RunTest(const FString& Parameters)
{
	FPIEAssertionResult Result = PIESequenceExpect::EvaluateExpectStep(
		TEXT("bad_metric"), TEXT("pawn_teleport_distance"), TEXT("delta_gt"), 100.f,
		TEXT("some_mark"), /*bFromMarkFound=*/true,
		FPIEMetricSample(), FPIEMetricSample());

	TestFalse("Unknown metric must produce a failed assertion, not a crash or silent pass", Result.bPassed);
	TestTrue("Failure message should name the bad metric", Result.Message.Contains(TEXT("pawn_teleport_distance")));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateExpectStep_UnknownOpFails,
	"UnrealClaude.PIESequence.Expect.EvaluateExpectStep.UnknownOpFails",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateExpectStep_UnknownOpFails::RunTest(const FString& Parameters)
{
	FPIEAssertionResult Result = PIESequenceExpect::EvaluateExpectStep(
		TEXT("bad_op"), TEXT("pawn_pos"), TEXT("delta_maybe"), 100.f,
		TEXT("some_mark"), /*bFromMarkFound=*/true,
		FPIEMetricSample(), FPIEMetricSample());

	TestFalse("Unknown op must produce a failed assertion, not a crash or silent pass", Result.bPassed);
	TestTrue("Failure message should name the bad op", Result.Message.Contains(TEXT("delta_maybe")));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateExpectStep_WalkForwardMovesPawnPasses,
	"UnrealClaude.PIESequence.Expect.EvaluateExpectStep.WalkForwardMovesPawnPasses",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateExpectStep_WalkForwardMovesPawnPasses::RunTest(const FString& Parameters)
{
	// Mirrors the ticket's own example JSON: mark pre_walk, then expect pawn_pos delta_gt 100.
	FPIEMetricSample PreWalk;
	PreWalk.bHasPawn = true;
	PreWalk.PawnPos = FVector(0.f, 0.f, 0.f);

	FPIEMetricSample PostWalk;
	PostWalk.bHasPawn = true;
	PostWalk.PawnPos = FVector(250.f, 0.f, 0.f);

	FPIEAssertionResult Result = PIESequenceExpect::EvaluateExpectStep(
		TEXT("walk_forward_moves_pawn"), TEXT("pawn_pos"), TEXT("delta_gt"), 100.f,
		TEXT("pre_walk"), /*bFromMarkFound=*/true,
		PreWalk, PostWalk);

	TestTrue("Pawn moved 250 units, well past the 100 threshold", Result.bPassed);
	TestEqual("Measured should be the actual distance moved", Result.Measured, 250.f, 0.01f);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_EvaluateExpectStep_NoMovementFailsDeltaGt,
	"UnrealClaude.PIESequence.Expect.EvaluateExpectStep.NoMovementFailsDeltaGt",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_EvaluateExpectStep_NoMovementFailsDeltaGt::RunTest(const FString& Parameters)
{
	// This is the exact bug MACH-147 exists to catch: injected input, but the pawn never moved.
	FPIEMetricSample Sample;
	Sample.bHasPawn = true;
	Sample.PawnPos = FVector(100.f, 200.f, 0.f);

	FPIEAssertionResult Result = PIESequenceExpect::EvaluateExpectStep(
		TEXT("walk_forward_moves_pawn"), TEXT("pawn_pos"), TEXT("delta_gt"), 100.f,
		TEXT("pre_walk"), /*bFromMarkFound=*/true,
		Sample, Sample);

	TestFalse("Zero movement must fail a delta_gt assertion", Result.bPassed);
	TestEqual("Measured distance should be zero", Result.Measured, 0.f, 0.01f);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_MissingMetricSample,
	"UnrealClaude.PIESequence.Expect.EvaluateExpectStep.MissingMetricSample",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_MissingMetricSample::RunTest(const FString& Parameters)
{
	const FPIEAssertionResult Result = PIESequenceExpect::EvaluateExpectStep(
		TEXT("missing_pawn"), TEXT("pawn_pos"), TEXT("unchanged"), 0.f, TEXT("origin"),
		true, FPIEMetricSample(), FPIEMetricSample());
	TestFalse("Missing pawn samples must fail even for an unchanged check", Result.bPassed);
	TestTrue("Failure explains the unavailable metric", Result.Message.Contains(TEXT("unavailable")));
	return true;
}

// ===== ComputeVerdict (the "zero expect steps => unverified" rollup rule) =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeVerdict_EmptyIsUnverified,
	"UnrealClaude.PIESequence.Expect.ComputeVerdict.EmptyIsUnverified",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeVerdict_EmptyIsUnverified::RunTest(const FString& Parameters)
{
	// A sequence with zero expect steps must never report "pass" — this is the core guardrail:
	// steps_executed/error=null alone is not proof anything was measured.
	TArray<FPIEAssertionResult> NoAssertions;
	TestEqual("Zero assertions must roll up to unverified, never pass",
		PIESequenceExpect::ComputeVerdict(NoAssertions), FString(TEXT("unverified")));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeVerdict_AllPassedIsPass,
	"UnrealClaude.PIESequence.Expect.ComputeVerdict.AllPassedIsPass",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeVerdict_AllPassedIsPass::RunTest(const FString& Parameters)
{
	FPIEAssertionResult A;
	A.bPassed = true;
	FPIEAssertionResult B;
	B.bPassed = true;

	TArray<FPIEAssertionResult> Assertions = { A, B };
	TestEqual("All assertions passing should roll up to pass",
		PIESequenceExpect::ComputeVerdict(Assertions), FString(TEXT("pass")));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FPIESequenceExpect_ComputeVerdict_AnySingleFailureIsFail,
	"UnrealClaude.PIESequence.Expect.ComputeVerdict.AnySingleFailureIsFail",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FPIESequenceExpect_ComputeVerdict_AnySingleFailureIsFail::RunTest(const FString& Parameters)
{
	FPIEAssertionResult Passing;
	Passing.bPassed = true;
	FPIEAssertionResult Failing;
	Failing.bPassed = false;

	TArray<FPIEAssertionResult> Assertions = { Passing, Failing };
	TestEqual("One failed assertion among passing ones should roll up to fail",
		PIESequenceExpect::ComputeVerdict(Assertions), FString(TEXT("fail")));

	return true;
}

#endif // WITH_DEV_AUTOMATION_TESTS
