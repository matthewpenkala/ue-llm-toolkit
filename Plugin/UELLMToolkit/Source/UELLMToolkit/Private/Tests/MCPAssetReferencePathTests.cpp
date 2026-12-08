// Copyright Natali Caggiano. All Rights Reserved.

#include "Misc/AutomationTest.h"

#if WITH_DEV_AUTOMATION_TESTS

#include "AssetRegistry/IAssetRegistry.h"
#include "Curves/CurveFloat.h"
#include "HAL/FileManager.h"
#include "MCP/Tools/MCPTool_AssetReferencePath.h"
#include "Misc/PackageName.h"
#include "Misc/Paths.h"
#include "Misc/ScopeExit.h"
#include "UObject/ObjectRedirector.h"
#include "UObject/Package.h"
#include "UObject/SavePackage.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPAssetReferencePathSaved,
	"UELLMToolkit.MCP.Tools.AssetReferencePath.Saved",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FMCPAssetReferencePathSaved::RunTest(const FString& Parameters)
{
	const FString Fixture = TEXT("UELLMToolkitReferencePath_") + FGuid::NewGuid().ToString(EGuidFormats::Digits);
	const FString Mount = TEXT("/") + Fixture + TEXT("/");
	const FString Directory = FPaths::ConvertRelativePathToFull(FPaths::ProjectSavedDir() / Fixture) + TEXT("/");
	IFileManager& Files = IFileManager::Get();
	if (!TestTrue(TEXT("Created an isolated fixture directory"), Files.MakeDirectory(*Directory, true)))
	{
		return false;
	}
	FPackageName::RegisterMountPoint(Mount, Directory);
	const FString SourceName = Mount + TEXT("Source");
	const FString TargetName = Mount + TEXT("Target");
	const FString SourceFile = FPackageName::LongPackageNameToFilename(SourceName, FPackageName::GetAssetPackageExtension());
	const FString TargetFile = FPackageName::LongPackageNameToFilename(TargetName, FPackageName::GetAssetPackageExtension());
	UPackage* SourcePackage = CreatePackage(*SourceName);
	UPackage* TargetPackage = CreatePackage(*TargetName);
	UObjectRedirector* Source = NewObject<UObjectRedirector>(SourcePackage, TEXT("Source"), RF_Public | RF_Standalone);
	UCurveFloat* Target = NewObject<UCurveFloat>(TargetPackage, TEXT("Target"), RF_Public | RF_Standalone);
	Source->DestinationObject = Target;
	ON_SCOPE_EXIT
	{
		Source->ClearFlags(RF_Public | RF_Standalone);
		Target->ClearFlags(RF_Public | RF_Standalone);
		SourcePackage->SetDirtyFlag(false);
		TargetPackage->SetDirtyFlag(false);
		FPackageName::UnRegisterMountPoint(Mount, Directory);
		Files.Delete(*SourceFile, false, true);
		Files.Delete(*TargetFile, false, true);
		Files.DeleteDirectory(*Directory, false, false);
	};

	FSavePackageArgs SaveArgs;
	SaveArgs.TopLevelFlags = RF_Public | RF_Standalone;
	if (!TestTrue(TEXT("Saved target"), UPackage::SavePackage(TargetPackage, Target, *TargetFile, SaveArgs))
		|| !TestTrue(TEXT("Saved source"), UPackage::SavePackage(SourcePackage, Source, *SourceFile, SaveArgs)))
	{
		return false;
	}
	IAssetRegistry::GetChecked().ScanFilesSynchronous({SourceFile, TargetFile}, /*bForceRescan=*/true);

	FMCPTool_AssetReferencePath Tool;
	const TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("from_package"), SourceName);
	Params->SetStringField(TEXT("to_package"), TargetName);
	Params->SetNumberField(TEXT("max_depth"), 1.5);
	TestFalse(TEXT("A fractional depth is rejected"), Tool.Execute(Params).bSuccess);
	Params->RemoveField(TEXT("max_depth"));
	const FMCPToolResult Found = Tool.Execute(Params);
	if (!TestTrue(TEXT("Found request succeeded"), Found.bSuccess && Found.Data.IsValid()))
	{
		AddError(Found.Message);
		return false;
	}
	TestEqual(TEXT("An on-disk registered reference is found"), Found.Data->GetStringField(TEXT("status")), FString(TEXT("found")));
	const TArray<TSharedPtr<FJsonValue>>& Edges = Found.Data->GetArrayField(TEXT("edges"));
	if (TestEqual(TEXT("One edge connects the two packages"), Edges.Num(), 1))
	{
		TestEqual(TEXT("Edge names its destination"), Edges[0]->AsObject()->GetStringField(TEXT("to")), TargetName);
		TestTrue(TEXT("Witness is a hard edge"), Edges[0]->AsObject()->GetBoolField(TEXT("hard")));
	}

	if (!TestTrue(TEXT("Removed target file without rescanning"), Files.Delete(*TargetFile, true, true)))
	{
		return false;
	}
	const FMCPToolResult MissingTarget = Tool.Execute(Params);
	if (!TestTrue(TEXT("A missing target can still be diagnosed"), MissingTarget.bSuccess && MissingTarget.Data.IsValid()))
	{
		AddError(MissingTarget.Message);
		return false;
	}
	TestEqual(TEXT("Missing target still has a positive witness"), MissingTarget.Data->GetStringField(TEXT("status")), FString(TEXT("found")));
	TestEqual(TEXT("A stale index does not hide absence from disk"),
		MissingTarget.Data->GetStringField(TEXT("target_availability")), FString(TEXT("missing_on_disk")));
	Params->SetStringField(TEXT("from_package"), TargetName);
	TestFalse(TEXT("A zero-hop request requires an available source"), Tool.Execute(Params).bSuccess);
	return true;
}

#endif
