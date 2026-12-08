// Copyright Natali Caggiano. All Rights Reserved.

/**
 * Unit tests for FWidgetEditor
 * Focus: widget class resolution, which accepts untrusted names from MCP callers
 * and must admit CommonUI / Widget Blueprint classes without admitting non-widgets.
 */

#include "CoreMinimal.h"
#include "Misc/AutomationTest.h"
#include "WidgetEditor.h"
#include "Components/TextBlock.h"
#include "Components/Widget.h"

#if WITH_DEV_AUTOMATION_TESTS

// ===== Widget Class Resolution Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_ResolveWidgetClass_ShortNames,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.ShortNames",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_ShortNames::RunTest(const FString& Parameters)
{
	// Hardcoded fast-path entries must keep resolving exactly as before.
	TestEqual("TextBlock should resolve to UTextBlock",
		FWidgetEditor::ResolveWidgetClass(TEXT("TextBlock")), UTextBlock::StaticClass());

	// Not in the hardcoded map: falls through to the /Script/UMG lookup.
	UClass* CheckBox = FWidgetEditor::ResolveWidgetClass(TEXT("CheckBox"));
	TestNotNull("CheckBox should resolve via the /Script/UMG fallback", CheckBox);
	if (CheckBox)
	{
		TestTrue("CheckBox should be a UWidget", CheckBox->IsChildOf(UWidget::StaticClass()));
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_ResolveWidgetClass_ScriptPaths,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.ScriptPaths",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_ScriptPaths::RunTest(const FString& Parameters)
{
	// Full class paths outside UMG must resolve. CommonUI is reached by runtime path
	// lookup only - the module is deliberately NOT a build dependency of this plugin.
	UClass* CommonTextBlock = FWidgetEditor::ResolveWidgetClass(TEXT("/Script/CommonUI.CommonTextBlock"));
	TestNotNull("/Script/CommonUI.CommonTextBlock should resolve", CommonTextBlock);
	if (CommonTextBlock)
	{
		TestTrue("CommonTextBlock should be a UWidget", CommonTextBlock->IsChildOf(UWidget::StaticClass()));
	}

	// A UMG class given as a full path resolves too (previously double-prefixed).
	TestEqual("/Script/UMG.TextBlock should resolve to UTextBlock",
		FWidgetEditor::ResolveWidgetClass(TEXT("/Script/UMG.TextBlock")), UTextBlock::StaticClass());

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_ResolveWidgetClass_RejectsNonWidgets,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.RejectsNonWidgets",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_RejectsNonWidgets::RunTest(const FString& Parameters)
{
	// Arbitrary paths now resolve, so a non-widget class must be rejected before it
	// can be handed to ConstructWidget<UWidget>.
	TestNull("/Script/Engine.Actor is not a widget",
		FWidgetEditor::ResolveWidgetClass(TEXT("/Script/Engine.Actor")));
	TestNull("/Script/CoreUObject.Object is not a widget",
		FWidgetEditor::ResolveWidgetClass(TEXT("/Script/CoreUObject.Object")));

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_ResolveWidgetClass_Garbage,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.Garbage",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_Garbage::RunTest(const FString& Parameters)
{
	TestNull("Empty name should not resolve", FWidgetEditor::ResolveWidgetClass(TEXT("")));
	TestNull("Unknown short name should not resolve",
		FWidgetEditor::ResolveWidgetClass(TEXT("NotARealWidgetClass")));
	TestNull("Unknown script path should not resolve",
		FWidgetEditor::ResolveWidgetClass(TEXT("/Script/NoSuchModule.NoSuchClass")));
	TestNull("Unknown content path should not resolve",
		FWidgetEditor::ResolveWidgetClass(TEXT("/Game/NoSuchFolder/NoSuchWidget")));

	return true;
}

#endif // WITH_DEV_AUTOMATION_TESTS
