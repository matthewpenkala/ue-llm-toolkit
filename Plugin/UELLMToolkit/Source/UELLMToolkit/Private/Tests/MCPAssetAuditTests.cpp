#include "Misc/AutomationTest.h"

#if WITH_DEV_AUTOMATION_TESTS

#include "AssetRegistry/IAssetRegistry.h"
#include "Curves/CurveFloat.h"
#include "HAL/FileManager.h"
#include "MCP/Tools/MCPTool_AssetAudit.h"
#include "Misc/PackageName.h"
#include "Misc/Paths.h"
#include "Misc/ScopeExit.h"
#include "UObject/ObjectRedirector.h"
#include "UObject/Package.h"
#include "UObject/SavePackage.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPAssetAuditScopeValidation,
	"UELLMToolkit.MCP.Tools.AssetAudit.ScopeValidation",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FMCPAssetAuditScopeValidation::RunTest(const FString& Parameters)
{
	FMCPTool_AssetAudit Tool;
	const TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	TestFalse(TEXT("A scope is required"), Tool.Execute(Params).bSuccess);
	Params->SetStringField(TEXT("folder_path"), TEXT("/Game"));
	Params->SetStringField(TEXT("package_path"), TEXT("/Game/AuditTest"));
	TestFalse(TEXT("Two competing scopes are rejected"), Tool.Execute(Params).bSuccess);
	Params->RemoveField(TEXT("package_path"));
	Params->SetNumberField(TEXT("limit"), 1.5);
	TestFalse(TEXT("Fractional limits are rejected"), Tool.Execute(Params).bSuccess);
	Params->SetNumberField(TEXT("limit"), 41);
	Params->SetNumberField(TEXT("dependency_limit"), 100);
	TestFalse(TEXT("Combined budgets are bounded"), Tool.Execute(Params).bSuccess);
	Params->RemoveField(TEXT("limit"));
	Params->RemoveField(TEXT("dependency_limit"));
	Params->SetStringField(TEXT("folder_path"), TEXT("/Game/Art"));
	Params->SetStringField(TEXT("after_package"), TEXT("/Game/Art2/Outside"));
	TestFalse(TEXT("The cursor must belong to the folder"), Tool.Execute(Params).bSuccess);
	Params->RemoveField(TEXT("after_package"));
	Params->SetStringField(TEXT("include_soft"), TEXT("yes"));
	TestFalse(TEXT("Boolean options reject strings"), Tool.Execute(Params).bSuccess);
	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPAssetAuditSavedPackages,
	"UELLMToolkit.MCP.Tools.AssetAudit.SavedPackages",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FMCPAssetAuditSavedPackages::RunTest(const FString& Parameters)
{
	const FString Fixture = TEXT("UELLMToolkitAudit_") + FGuid::NewGuid().ToString(EGuidFormats::Digits);
	const FString RootPath = TEXT("/") + Fixture + TEXT("/");
	const FString LocalPath = FPaths::ConvertRelativePathToFull(FPaths::ProjectSavedDir() / Fixture) + TEXT("/");
	IFileManager& Files = IFileManager::Get();
	if (!TestTrue(TEXT("Made the isolated audit test directory"), Files.MakeDirectory(*LocalPath, true)))
	{
		return false;
	}
	FPackageName::RegisterMountPoint(RootPath, LocalPath);
	const FString TargetName = RootPath + TEXT("Z_Target");
	const FString RedirectorName = RootPath + TEXT("A_Redirector");
	const FString TargetFile = FPackageName::LongPackageNameToFilename(TargetName, FPackageName::GetAssetPackageExtension());
	const FString RedirectorFile = FPackageName::LongPackageNameToFilename(RedirectorName, FPackageName::GetAssetPackageExtension());
	UPackage* TargetPackage = CreatePackage(*TargetName);
	UPackage* RedirectorPackage = CreatePackage(*RedirectorName);
	ON_SCOPE_EXIT
	{
		TargetPackage->SetDirtyFlag(false);
		RedirectorPackage->SetDirtyFlag(false);
		FPackageName::UnRegisterMountPoint(RootPath, LocalPath);
		Files.Delete(*TargetFile, false, true);
		Files.Delete(*RedirectorFile, false, true);
		Files.DeleteDirectory(*LocalPath, false, false);
	};

	UCurveFloat* Target = NewObject<UCurveFloat>(TargetPackage, TEXT("Z_Target"), RF_Public | RF_Standalone);
	UObjectRedirector* Redirector = NewObject<UObjectRedirector>(RedirectorPackage, TEXT("A_Redirector"), RF_Public | RF_Standalone);
	Redirector->DestinationObject = Target;
	ON_SCOPE_EXIT
	{
		Target->ClearFlags(RF_Public | RF_Standalone);
		Redirector->ClearFlags(RF_Public | RF_Standalone);
	};
	FSavePackageArgs SaveArgs;
	SaveArgs.TopLevelFlags = RF_Public | RF_Standalone;
	if (!TestTrue(TEXT("Saved the target package"), UPackage::SavePackage(TargetPackage, Target, *TargetFile, SaveArgs))
		|| !TestTrue(TEXT("Saved the redirector package"), UPackage::SavePackage(RedirectorPackage, Redirector, *RedirectorFile, SaveArgs)))
	{
		return false;
	}
	IAssetRegistry::GetChecked().ScanFilesSynchronous({TargetFile, RedirectorFile}, /*bForceRescan=*/true);

	FMCPTool_AssetAudit Tool;
	const TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("folder_path"), RootPath);
	Params->SetNumberField(TEXT("limit"), 1);
	const FMCPToolResult First = Tool.Execute(Params);
	if (!TestTrue(TEXT("First audit page succeeded"), First.bSuccess && First.Data.IsValid()))
	{
		AddError(First.Message);
		return false;
	}
	TestTrue(TEXT("There is a second page"), First.Data->GetBoolField(TEXT("has_more_packages")));
	TestEqual(TEXT("The cursor is the lexical first package"), First.Data->GetStringField(TEXT("next_after_package")), RedirectorName);
	TestEqual(TEXT("One redirector is present on the first page"), First.Data->GetIntegerField(TEXT("redirector_package_count")), 1);
	const TArray<TSharedPtr<FJsonValue>>& Packages = First.Data->GetArrayField(TEXT("packages"));
	if (!TestEqual(TEXT("The package budget returned one row"), Packages.Num(), 1))
	{
		return false;
	}
	const TArray<TSharedPtr<FJsonValue>>& Edges = Packages[0]->AsObject()->GetArrayField(TEXT("dependencies"));
	if (!TestEqual(TEXT("The redirector exposes its one non-script target"), Edges.Num(), 1))
	{
		return false;
	}
	const TSharedPtr<FJsonObject> Edge = Edges[0]->AsObject();
	TestEqual(TEXT("The dependency is the target package"), Edge->GetStringField(TEXT("package")), TargetName);
	TestTrue(TEXT("The dependency is hard"), Edge->GetBoolField(TEXT("hard")));
	TestEqual(TEXT("The existing target is available"), Edge->GetStringField(TEXT("availability")), FString(TEXT("available")));

	Params->SetStringField(TEXT("after_package"), RedirectorName);
	const FMCPToolResult Second = Tool.Execute(Params);
	if (!TestTrue(TEXT("Second audit page succeeded"), Second.bSuccess && Second.Data.IsValid()))
	{
		return false;
	}
	TestFalse(TEXT("The second page completes the folder"), Second.Data->GetBoolField(TEXT("has_more_packages")));
	const TArray<TSharedPtr<FJsonValue>>& SecondPackages = Second.Data->GetArrayField(TEXT("packages"));
	if (TestEqual(TEXT("The second page contains one package"), SecondPackages.Num(), 1))
	{
		TestEqual(TEXT("The second page contains the target"), SecondPackages[0]->AsObject()->GetStringField(TEXT("package")), TargetName);
	}

	if (!TestTrue(TEXT("Removed the target file without rescanning the registry"), Files.Delete(*TargetFile, true, true)))
	{
		return false;
	}
	const TSharedRef<FJsonObject> SingleParams = MakeShared<FJsonObject>();
	SingleParams->SetStringField(TEXT("package_path"), RedirectorName);
	const FMCPToolResult Missing = Tool.Execute(SingleParams);
	if (!TestTrue(TEXT("Single package audit succeeded"), Missing.bSuccess && Missing.Data.IsValid()))
	{
		return false;
	}
	TestEqual(TEXT("The removed file is a missing hard edge even if the registry still remembers it"),
		Missing.Data->GetIntegerField(TEXT("missing_hard_edge_count")), 1);
	return true;
}

#endif
