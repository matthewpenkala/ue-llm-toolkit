// Copyright Natali Caggiano. All Rights Reserved.

/**
 * Unit tests for FWidgetEditor
 * Focus: widget class resolution, which accepts untrusted names from MCP callers
 * and must admit CommonUI / Widget Blueprint classes without admitting non-widgets.
 */

#include "CoreMinimal.h"
#include "Misc/AutomationTest.h"
#include "Misc/PackageName.h"
#include "Blueprint/UserWidget.h"
#include "Blueprint/WidgetBlueprintGeneratedClass.h"
#include "Blueprint/WidgetTree.h"
#include "Components/CanvasPanel.h"
#include "Components/MultiLineEditableText.h"
#include "Components/PanelWidget.h"
#include "Components/TextBlock.h"
#include "Dom/JsonObject.h"
#include "Kismet2/KismetEditorUtilities.h"
#include "UObject/Package.h"
#include "WidgetBlueprint.h"
#include "WidgetEditor.h"

#if WITH_DEV_AUTOMATION_TESTS

static UWidgetBlueprint* CreateWidgetBlueprintFixture(FName BlueprintName)
{
	const FString PackagePath = FString(TEXT("/Game/UELLMToolkitTests"))
		/ FGuid::NewGuid().ToString(EGuidFormats::Digits) / BlueprintName.ToString();
	UPackage* Package = CreatePackage(*PackagePath);
	UWidgetBlueprint* Blueprint = Cast<UWidgetBlueprint>(FKismetEditorUtilities::CreateBlueprint(
		UUserWidget::StaticClass(), Package, BlueprintName, BPTYPE_Normal,
		UWidgetBlueprint::StaticClass(), UWidgetBlueprintGeneratedClass::StaticClass()));
	if (Blueprint)
	{
		Blueprint->ClearFlags(RF_Standalone | RF_Public);
	}
	Package->SetDirtyFlag(false);
	return Blueprint;
}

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
	TestEqual("MultiLineEditableText should resolve via the /Script/UMG fallback",
		FWidgetEditor::ResolveWidgetClass(TEXT("MultiLineEditableText")), UMultiLineEditableText::StaticClass());

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_ResolveWidgetClass_ScriptPaths,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.ScriptPaths",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_ScriptPaths::RunTest(const FString& Parameters)
{
	// A widget class from an optional module is only available while that module is loaded.
	constexpr TCHAR CommonTextPath[] = TEXT("/Script/CommonUI.CommonTextBlock");
	UClass* LoadedCommonTextBlock = FindObject<UClass>(nullptr, CommonTextPath);
	TestEqual("Explicit path lookup should reflect availability of the optional class",
		FWidgetEditor::ResolveWidgetClass(CommonTextPath), LoadedCommonTextBlock);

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
	FWidgetEditor_ResolveWidgetClass_RejectsAbstract,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.RejectsAbstract",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_RejectsAbstract::RunTest(const FString& Parameters)
{
	TestTrue("The PanelWidget fixture is abstract", UPanelWidget::StaticClass()->HasAnyClassFlags(CLASS_Abstract));
	TestNull("An abstract widget class cannot be constructed",
		FWidgetEditor::ResolveWidgetClass(TEXT("/Script/UMG.PanelWidget")));
	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_ResolveWidgetClass_UnsavedBlueprint,
	"UELLMToolkit.WidgetEditor.ResolveWidgetClass.UnsavedBlueprint",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_ResolveWidgetClass_UnsavedBlueprint::RunTest(const FString& Parameters)
{
	UWidgetBlueprint* Blueprint = CreateWidgetBlueprintFixture(FName(TEXT("W_UnsavedClassFixture")));
	if (!TestNotNull("The Widget Blueprint fixture was created", Blueprint))
	{
		return false;
	}

	UClass* GeneratedClass = Blueprint->GeneratedClass;
	TestNotNull("The fixture has a generated class", GeneratedClass);
	const FString PackagePath = Blueprint->GetPackage()->GetName();
	TestFalse("The fixture package has never been saved", FPackageName::DoesPackageExist(PackagePath));
	TestEqual("A package path resolves its in-memory generated class",
		FWidgetEditor::ResolveWidgetClass(PackagePath), GeneratedClass);
	TestEqual("An asset object path resolves its in-memory generated class",
		FWidgetEditor::ResolveWidgetClass(Blueprint->GetPathName()), GeneratedClass);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FWidgetEditor_AddWidget_RejectsCircularBlueprints,
	"UELLMToolkit.WidgetEditor.AddWidget.RejectsCircularBlueprints",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FWidgetEditor_AddWidget_RejectsCircularBlueprints::RunTest(const FString& Parameters)
{
	UWidgetBlueprint* Owner = CreateWidgetBlueprintFixture(FName(TEXT("W_CycleOwner")));
	UWidgetBlueprint* Child = CreateWidgetBlueprintFixture(FName(TEXT("W_CycleChild")));
	if (!TestNotNull("The owner fixture was created", Owner) ||
		!TestNotNull("The candidate fixture was created", Child) ||
		!TestNotNull("The owner fixture has a generated class", Owner->GeneratedClass.Get()) ||
		!TestNotNull("The candidate fixture has a generated class", Child->GeneratedClass.Get()))
	{
		return false;
	}

	UCanvasPanel* Root = Owner->WidgetTree->ConstructWidget<UCanvasPanel>(
		UCanvasPanel::StaticClass(), FName(TEXT("CycleRoot")));
	Owner->WidgetTree->RootWidget = Root;
	Owner->GetPackage()->SetDirtyFlag(false);
	Child->WidgetTree->RootWidget = Child->WidgetTree->ConstructWidget<UWidget>(
		Owner->GeneratedClass.Get(), FName(TEXT("BackReference")));
	Child->GetPackage()->SetDirtyFlag(false);

	const TSharedPtr<FJsonObject> Direct = FWidgetEditor::AddWidget(
		Owner, Owner->GetPathName(), TEXT("DirectCycle"), FString());
	const TSharedPtr<FJsonObject> Indirect = FWidgetEditor::AddWidget(
		Owner, Child->GetPathName(), TEXT("IndirectCycle"), FString());
	TestFalse("A Widget Blueprint cannot contain itself", Direct->GetBoolField(TEXT("success")));
	TestTrue("The direct rejection identifies the cycle", Direct->GetStringField(TEXT("error")).Contains(TEXT("circular")));
	TestFalse("A child that already contains the owner is rejected", Indirect->GetBoolField(TEXT("success")));
	TestTrue("The indirect rejection identifies the cycle", Indirect->GetStringField(TEXT("error")).Contains(TEXT("circular")));
	TestEqual("Rejected widgets leave the parent tree unchanged", Root->GetChildrenCount(), 0);
	TestFalse("Rejected widgets leave the owner package clean", Owner->GetPackage()->IsDirty());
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
