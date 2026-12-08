#include "Misc/AutomationTest.h"

#if WITH_DEV_AUTOMATION_TESTS

#include "BlueprintEditorSettings.h"
#include "Dom/JsonValue.h"
#include "EdGraph/EdGraph.h"
#include "EdGraphSchema_K2.h"
#include "Engine/BlueprintGeneratedClass.h"
#include "GameFramework/Actor.h"
#include "HAL/FileManager.h"
#include "K2Node_CallFunction.h"
#include "K2Node_CustomEvent.h"
#include "Kismet2/KismetEditorUtilities.h"
#include "MCP/Tools/MCPTool_BlueprintDiagnostics.h"
#include "Misc/PackageName.h"
#include "Misc/ScopeExit.h"
#include "UObject/Package.h"

namespace
{
	TSharedRef<FJsonObject> MakeRequest(const TArray<FString>& Paths)
	{
		TArray<TSharedPtr<FJsonValue>> JsonPaths;
		for (const FString& Path : Paths)
		{
			JsonPaths.Add(MakeShared<FJsonValueString>(Path));
		}
		TSharedRef<FJsonObject> Request = MakeShared<FJsonObject>();
		Request->SetArrayField(TEXT("asset_paths"), MoveTemp(JsonPaths));
		return Request;
	}

	UBlueprint* CreateBlueprintFixture(const FString& Root, const FName Name)
	{
		UPackage* Package = CreatePackage(*(Root / Name.ToString()));
		return FKismetEditorUtilities::CreateBlueprint(AActor::StaticClass(), Package, Name,
			BPTYPE_Normal, UBlueprint::StaticClass(), UBlueprintGeneratedClass::StaticClass());
	}

	void ReleaseBlueprintFixture(UBlueprint* Blueprint)
	{
		Blueprint->ClearFlags(RF_Public | RF_Standalone);
		Blueprint->GetPackage()->SetDirtyFlag(false);
	}
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FBlueprintDiagnostics_RequestValidation,
	"UELLMToolkit.BlueprintDiagnostics.RequestValidation",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FBlueprintDiagnostics_RequestValidation::RunTest(const FString& Parameters)
{
	FMCPTool_BlueprintDiagnostics Tool;
	TestFalse(TEXT("Empty batch is rejected"), Tool.Execute(MakeRequest({})).bSuccess);
	TestFalse(TEXT("Engine paths are rejected"), Tool.Execute(MakeRequest({TEXT("/Engine/Tests/Blueprint")})).bSuccess);
	TestFalse(TEXT("Subobject paths are rejected"),
		Tool.Execute(MakeRequest({TEXT("/Game/Blueprint.Blueprint:Child")})).bSuccess);

	TArray<FString> Oversized;
	Oversized.Init(TEXT("/Game/Blueprint"), 17);
	TestFalse(TEXT("Raw batch limit applies before deduplication"), Tool.Execute(MakeRequest(Oversized)).bSuccess);

	const TSharedRef<FJsonObject> InvalidLimit = MakeRequest({TEXT("/Game/Blueprint")});
	InvalidLimit->SetNumberField(TEXT("max_messages_per_asset"), 1.5);
	TestFalse(TEXT("Fractional diagnostic cap is rejected"), Tool.Execute(InvalidLimit).bSuccess);
	InvalidLimit->SetStringField(TEXT("max_messages_per_asset"), TEXT("2"));
	TestFalse(TEXT("String diagnostic cap is rejected"), Tool.Execute(InvalidLimit).bSuccess);
	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FBlueprintDiagnostics_CompilerEvidence,
	"UELLMToolkit.BlueprintDiagnostics.CompilerEvidence",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FBlueprintDiagnostics_CompilerEvidence::RunTest(const FString& Parameters)
{
	const FString Root = TEXT("/Game/UELLMToolkitTests/BlueprintDiagnostics_") +
		FGuid::NewGuid().ToString(EGuidFormats::Digits);
	UBlueprint* Valid = CreateBlueprintFixture(Root, TEXT("BP_Valid"));
	UBlueprint* Broken = CreateBlueprintFixture(Root, TEXT("BP_Broken"));
	if (!TestNotNull(TEXT("Valid fixture"), Valid) || !TestNotNull(TEXT("Broken fixture"), Broken))
	{
		if (Valid) { ReleaseBlueprintFixture(Valid); }
		if (Broken) { ReleaseBlueprintFixture(Broken); }
		return false;
	}
	ON_SCOPE_EXIT
	{
		ReleaseBlueprintFixture(Valid);
		ReleaseBlueprintFixture(Broken);
	};

	UEdGraph* Graph = Broken->UbergraphPages.IsEmpty() ? nullptr : Broken->UbergraphPages[0];
	if (!TestNotNull(TEXT("Fixture event graph"), Graph))
	{
		return false;
	}

	FGraphNodeCreator<UK2Node_CustomEvent> EventCreator(*Graph);
	UK2Node_CustomEvent* Event = EventCreator.CreateNode();
	Event->CustomFunctionName = TEXT("DiagnosticFixtureEvent");
	EventCreator.Finalize();

	UFunction* KnownFunction = AActor::StaticClass()->FindFunctionByName(
		GET_FUNCTION_NAME_CHECKED(AActor, SetActorTickEnabled));
	if (!TestNotNull(TEXT("Fixture function"), KnownFunction))
	{
		return false;
	}
	FGraphNodeCreator<UK2Node_CallFunction> CallCreator(*Graph);
	UK2Node_CallFunction* Call = CallCreator.CreateNode();
	Call->SetFromFunction(KnownFunction);
	CallCreator.Finalize();

	UEdGraphPin* EventOutput = Event->FindPin(UEdGraphSchema_K2::PN_Then);
	UEdGraphPin* CallInput = Call->FindPin(UEdGraphSchema_K2::PN_Execute);
	if (!TestNotNull(TEXT("Fixture event output"), EventOutput) ||
		!TestNotNull(TEXT("Fixture call input"), CallInput))
	{
		return false;
	}
	EventOutput->MakeLinkTo(CallInput);
	const FString MissingFunction = TEXT("ToolkitDiagnosticMissingFunction");
	Call->FunctionReference.SetSelfMember(FName(*MissingFunction));
	const FGuid ExpectedNodeId = Call->NodeGuid;
	Broken->MarkPackageDirty();
	Valid->MarkPackageDirty();

	const FString ValidPackage = Valid->GetPackage()->GetName();
	const FString BrokenPackage = Broken->GetPackage()->GetName();
	const FString ValidFilename = FPackageName::LongPackageNameToFilename(ValidPackage, FPackageName::GetAssetPackageExtension());
	const FString BrokenFilename = FPackageName::LongPackageNameToFilename(BrokenPackage, FPackageName::GetAssetPackageExtension());
	ON_SCOPE_EXIT
	{
		// Only these run-specific fixture files could be left by an autosave regression.
		IFileManager::Get().Delete(*ValidFilename, false, false, true);
		IFileManager::Get().Delete(*BrokenFilename, false, false, true);
	};
	UBlueprintEditorSettings* Settings = GetMutableDefault<UBlueprintEditorSettings>();
	const TEnumAsByte<ESaveOnCompile> OldSaveSetting = Settings->SaveOnCompile;
	Settings->SaveOnCompile = SoC_Always;
	ON_SCOPE_EXIT
	{
		Settings->SaveOnCompile = OldSaveSetting;
	};

	const TSharedRef<FJsonObject> Request = MakeRequest({
		ValidPackage, Valid->GetPathName(), Broken->GetPathName(), Root / TEXT("Missing")
	});
	FMCPTool_BlueprintDiagnostics Tool;
	const FMCPToolResult Result = Tool.Execute(Request);
	if (!TestTrue(TEXT("Compiler failure is result data"), Result.bSuccess && Result.Data.IsValid()))
	{
		return false;
	}

	TestFalse(TEXT("Mixed batch fails the compile gate"), Result.Data->GetBoolField(TEXT("pass")));
	TestEqual(TEXT("Package and object spellings are deduplicated"),
		Result.Data->GetIntegerField(TEXT("duplicates_skipped")), 1);
	TestEqual(TEXT("One fixture passed"), Result.Data->GetIntegerField(TEXT("passed")), 1);
	TestEqual(TEXT("One fixture failed compilation"), Result.Data->GetIntegerField(TEXT("failed")), 1);
	TestEqual(TEXT("One missing fixture is unavailable"), Result.Data->GetIntegerField(TEXT("unavailable")), 1);
	TestFalse(TEXT("Successful compile does not save"), IFileManager::Get().FileExists(*ValidFilename));
	TestFalse(TEXT("Failed compile does not save"), IFileManager::Get().FileExists(*BrokenFilename));

	const TArray<TSharedPtr<FJsonValue>>& Assets = Result.Data->GetArrayField(TEXT("assets"));
	if (!TestEqual(TEXT("One result per unique path"), Assets.Num(), 3))
	{
		return false;
	}
	const TSharedPtr<FJsonObject> Failed = Assets[1]->AsObject();
	TestTrue(TEXT("Actual compiler reported an error"), Failed->GetIntegerField(TEXT("error_count")) > 0);
	bool bFoundMissingCall = false;
	bool bFoundLocation = false;
	for (const TSharedPtr<FJsonValue>& Entry : Failed->GetArrayField(TEXT("diagnostics")))
	{
		const TSharedPtr<FJsonObject> Diagnostic = Entry->AsObject();
		if (Diagnostic->GetStringField(TEXT("message")).Contains(MissingFunction))
		{
			bFoundMissingCall = true;
			FString Guid;
			FString GraphName;
			bFoundLocation |= Diagnostic->TryGetStringField(TEXT("node_guid"), Guid)
				&& Guid == ExpectedNodeId.ToString(EGuidFormats::DigitsWithHyphens)
				&& Diagnostic->TryGetStringField(TEXT("graph"), GraphName)
				&& GraphName == Graph->GetName();
		}
	}
	TestTrue(TEXT("Diagnostic explains the missing function"), bFoundMissingCall);
	TestTrue(TEXT("Compiler tokens locate the source node and graph"), bFoundLocation);
	return true;
}

#endif
