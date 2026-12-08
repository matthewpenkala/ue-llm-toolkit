// Copyright Natali Caggiano. All Rights Reserved.

#include "Misc/AutomationTest.h"

#if WITH_DEV_AUTOMATION_TESTS

#include "Blueprint/WidgetTree.h"
#include "Components/TextBlock.h"
#include "WidgetBlueprint.h"
#include "WidgetEditor.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(FWidgetRenderTransformTest,
	"UELLMToolkit.WidgetEditor.RenderTransform",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FWidgetRenderTransformTest::RunTest(const FString& Parameters)
{
	UWidgetBlueprint* Blueprint = NewObject<UWidgetBlueprint>(GetTransientPackage());
	Blueprint->WidgetTree = NewObject<UWidgetTree>(Blueprint);
	const FName WidgetName(TEXT("TransformFixture"));
	UTextBlock* Widget = Blueprint->WidgetTree->ConstructWidget<UTextBlock>(UTextBlock::StaticClass(), WidgetName);
	Blueprint->WidgetTree->RootWidget = Widget;
	Widget->SetRenderScale(FVector2D(2.0, 3.0));
	Widget->SetRenderTransformPivot(FVector2D(0.25, 0.75));

	const TSharedRef<FJsonObject> Properties = MakeShared<FJsonObject>();
	const TSharedRef<FJsonObject> Transform = MakeShared<FJsonObject>();
	Transform->SetNumberField(TEXT("angle"), 30.0);
	Properties->SetObjectField(TEXT("render_transform"), Transform);
	const TSharedRef<FJsonObject> Pivot = MakeShared<FJsonObject>();
	Pivot->SetNumberField(TEXT("x"), 0.125);
	Properties->SetObjectField(TEXT("render_transform_pivot"), Pivot);

	const TSharedPtr<FJsonObject> Updated = FWidgetEditor::SetWidgetProperty(Blueprint, WidgetName.ToString(), Properties);
	TestTrue("A valid partial transform and pivot update succeeds", Updated->GetBoolField(TEXT("success")));
	TestEqual("Angle is updated", Widget->GetRenderTransform().Angle, 30.0f);
	TestEqual("Scale is preserved", Widget->GetRenderTransform().Scale, FVector2D(2.0, 3.0));
	TestEqual("Omitted pivot axis is preserved", Widget->GetRenderTransformPivot(), FVector2D(0.125, 0.75));

	Transform->SetNumberField(TEXT("angle"), 90.0);
	Pivot->SetStringField(TEXT("y"), TEXT("invalid"));
	const TSharedPtr<FJsonObject> Invalid = FWidgetEditor::SetWidgetProperty(Blueprint, WidgetName.ToString(), Properties);
	TestFalse("Invalid transform field is rejected", Invalid->GetBoolField(TEXT("success")));
	TestEqual("A rejected update does not change the angle", Widget->GetRenderTransform().Angle, 30.0f);
	return true;
}

#endif // WITH_DEV_AUTOMATION_TESTS
