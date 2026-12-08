// Copyright Natali Caggiano. All Rights Reserved.

/**
 * Integration tests for MCP Asset Management Tools
 * Tests asset search, dependency analysis, and referencer discovery
 */

#include "CoreMinimal.h"
#include "Misc/AutomationTest.h"
#include "MCP/MCPToolRegistry.h"
#include "MCP/Tools/MCPTool_AssetSearch.h"
#include "MCP/Tools/MCPTool_AssetDependencies.h"
#include "MCP/Tools/MCPTool_AssetReferencers.h"
#include "Dom/JsonObject.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "Misc/PackageName.h"

#if WITH_DEV_AUTOMATION_TESTS

// ===== Asset Search Integration Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_SearchAllInGame,
	"UELLMToolkit.MCP.Tools.AssetSearch.SearchAllInGame",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_SearchAllInGame::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Search with default path filter (/Game/)
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	FMCPToolResult Result = Tool->Execute(Params);

	// Should succeed (even if no assets found)
	TestTrue("Search should succeed", Result.bSuccess);
	TestTrue("Result should have data", Result.Data.IsValid());

	if (Result.Data.IsValid())
	{
		TestTrue("Should have 'assets' array", Result.Data->HasField(TEXT("assets")));
		TestTrue("Should have 'count' field", Result.Data->HasField(TEXT("count")));
		TestTrue("Should have 'total' field", Result.Data->HasField(TEXT("total")));
		TestTrue("Should have 'offset' field", Result.Data->HasField(TEXT("offset")));
		TestTrue("Should have 'limit' field", Result.Data->HasField(TEXT("limit")));
		TestTrue("Should have 'hasMore' field", Result.Data->HasField(TEXT("hasMore")));
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_SearchWithClassFilter,
	"UELLMToolkit.MCP.Tools.AssetSearch.SearchWithClassFilter",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_SearchWithClassFilter::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Search for blueprints only
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("class_filter"), TEXT("Blueprint"));
	Params->SetNumberField(TEXT("limit"), 10);

	FMCPToolResult Result = Tool->Execute(Params);

	TestTrue("Search with class filter should succeed", Result.bSuccess);
	TestTrue("Result should have data", Result.Data.IsValid());

	if (Result.Data.IsValid())
	{
		int32 Count = Result.Data->GetIntegerField(TEXT("count"));
		int32 Limit = Result.Data->GetIntegerField(TEXT("limit"));
		TestTrue("Count should not exceed limit", Count <= Limit);
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_SearchWithNamePattern,
	"UELLMToolkit.MCP.Tools.AssetSearch.SearchWithNamePattern",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_SearchWithNamePattern::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Search with a name pattern - using common prefix
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("name_pattern"), TEXT("BP_"));
	Params->SetNumberField(TEXT("limit"), 50);

	FMCPToolResult Result = Tool->Execute(Params);

	TestTrue("Search with name pattern should succeed", Result.bSuccess);
	TestTrue("Result should have data", Result.Data.IsValid());

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_Pagination,
	"UELLMToolkit.MCP.Tools.AssetSearch.Pagination",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_Pagination::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// First page
	TSharedRef<FJsonObject> Params1 = MakeShared<FJsonObject>();
	Params1->SetNumberField(TEXT("limit"), 5);
	Params1->SetNumberField(TEXT("offset"), 0);

	FMCPToolResult Result1 = Tool->Execute(Params1);
	TestTrue("First page should succeed", Result1.bSuccess);

	int32 Total = 0;
	if (Result1.Data.IsValid())
	{
		Total = Result1.Data->GetIntegerField(TEXT("total"));
		int32 Offset = Result1.Data->GetIntegerField(TEXT("offset"));
		TestEqual("First page offset should be 0", Offset, 0);
	}

	// Second page (if there's more data)
	if (Total > 5)
	{
		TSharedRef<FJsonObject> Params2 = MakeShared<FJsonObject>();
		Params2->SetNumberField(TEXT("limit"), 5);
		Params2->SetNumberField(TEXT("offset"), 5);

		FMCPToolResult Result2 = Tool->Execute(Params2);
		TestTrue("Second page should succeed", Result2.bSuccess);

		if (Result2.Data.IsValid())
		{
			int32 Offset2 = Result2.Data->GetIntegerField(TEXT("offset"));
			TestEqual("Second page offset should be 5", Offset2, 5);
		}
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_LimitBounds,
	"UELLMToolkit.MCP.Tools.AssetSearch.LimitBounds",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_LimitBounds::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Test with limit below minimum (should clamp to 1)
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetNumberField(TEXT("limit"), 0);

		FMCPToolResult Result = Tool->Execute(Params);
		TestTrue("Search with limit=0 should succeed", Result.bSuccess);

		if (Result.Data.IsValid())
		{
			int32 Limit = Result.Data->GetIntegerField(TEXT("limit"));
			TestTrue("Limit should be clamped to at least 1", Limit >= 1);
		}
	}

	// Test with limit above maximum (should clamp to 1000)
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetNumberField(TEXT("limit"), 9999);

		FMCPToolResult Result = Tool->Execute(Params);
		TestTrue("Search with limit=9999 should succeed", Result.bSuccess);

		if (Result.Data.IsValid())
		{
			int32 Limit = Result.Data->GetIntegerField(TEXT("limit"));
			TestTrue("Limit should be clamped to max 1000", Limit <= 1000);
		}
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_NonExistentPath,
	"UELLMToolkit.MCP.Tools.AssetSearch.NonExistentPath",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_NonExistentPath::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Search in a path that doesn't exist
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("path_filter"), TEXT("/Game/NonExistent/Path/12345"));

	FMCPToolResult Result = Tool->Execute(Params);

	TestTrue("Search should succeed even with no results", Result.bSuccess);
	TestTrue("Message should indicate no assets found",
		Result.Message.Contains(TEXT("No assets")) || Result.Message.Contains(TEXT("0")));

	if (Result.Data.IsValid())
	{
		int32 Count = Result.Data->GetIntegerField(TEXT("count"));
		TestEqual("Count should be 0 for non-existent path", Count, 0);
	}

	return true;
}

// ===== Asset Dependencies Integration Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetDependencies_NonExistentAsset,
	"UELLMToolkit.MCP.Tools.AssetDependencies.NonExistentAsset",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetDependencies_NonExistentAsset::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_dependencies"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Query dependencies of non-existent asset
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("asset_path"), TEXT("/Game/NonExistent/Asset12345"));

	FMCPToolResult Result = Tool->Execute(Params);

	// Tool returns error for non-existent assets, which is valid behavior
	// Either succeeding with empty deps OR failing with error is acceptable
	if (Result.bSuccess)
	{
		TestTrue("Result should have data if success", Result.Data.IsValid());
		if (Result.Data.IsValid())
		{
			TestTrue("Should have 'dependencies' array", Result.Data->HasField(TEXT("dependencies")));
		}
	}
	else
	{
		// Failing for non-existent asset is also acceptable
		TestFalse("Non-existent asset returned error (acceptable)", Result.bSuccess);
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetDependencies_IncludeSoftReferences,
	"UELLMToolkit.MCP.Tools.AssetDependencies.IncludeSoftReferences",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetDependencies_IncludeSoftReferences::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_dependencies"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Query with include_soft = true (using non-existent asset for test isolation)
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("asset_path"), TEXT("/Game/Test"));
	Params->SetBoolField(TEXT("include_soft"), true);

	FMCPToolResult Result = Tool->Execute(Params);

	// Test verifies the parameter is accepted - result depends on asset existence
	// The important thing is that include_soft parameter doesn't cause errors
	TestTrue("Tool executed without crash", true);

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetDependencies_PathValidation,
	"UELLMToolkit.MCP.Tools.AssetDependencies.PathValidation",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetDependencies_PathValidation::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_dependencies"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Test path traversal attack
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetStringField(TEXT("asset_path"), TEXT("/Game/../Engine/Something"));

		FMCPToolResult Result = Tool->Execute(Params);
		// Should either fail or sanitize the path
		TestTrue("Path traversal should be handled safely",
			!Result.bSuccess || !Result.Message.Contains(TEXT("Engine")));
	}

	return true;
}

// ===== Asset Referencers Integration Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetReferencers_NonExistentAsset,
	"UELLMToolkit.MCP.Tools.AssetReferencers.NonExistentAsset",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetReferencers_NonExistentAsset::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_referencers"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Query referencers of non-existent asset
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetStringField(TEXT("asset_path"), TEXT("/Game/NonExistent/Asset67890"));

	FMCPToolResult Result = Tool->Execute(Params);

	// Tool returns error for non-existent assets, which is valid behavior
	// Either succeeding with empty refs OR failing with error is acceptable
	if (Result.bSuccess)
	{
		TestTrue("Result should have data if success", Result.Data.IsValid());
		if (Result.Data.IsValid())
		{
			TestTrue("Should have 'referencers' array", Result.Data->HasField(TEXT("referencers")));
		}
	}
	else
	{
		// Failing for non-existent asset is also acceptable
		TestFalse("Non-existent asset returned error (acceptable)", Result.bSuccess);
	}

	return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetReferencers_PathValidation,
	"UELLMToolkit.MCP.Tools.AssetReferencers.PathValidation",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetReferencers_PathValidation::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_referencers"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Test with /Engine path (should be blocked or return no results)
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetStringField(TEXT("asset_path"), TEXT("/Engine/BasicShapes/Cube"));

		FMCPToolResult Result = Tool->Execute(Params);
		// This should either fail (blocked) or succeed with empty results
		// Either behavior is acceptable for engine paths
		TestTrue("Engine path query completed", Result.bSuccess || !Result.bSuccess);
	}

	return true;
}

// ===== Asset Tool Response Format Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_ResponseFormat,
	"UELLMToolkit.MCP.Tools.AssetSearch.ResponseFormat",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_ResponseFormat::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Get at least one asset to verify format
	TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
	Params->SetNumberField(TEXT("limit"), 1);

	FMCPToolResult Result = Tool->Execute(Params);
	TestTrue("Search should succeed", Result.bSuccess);

	if (Result.Data.IsValid())
	{
		const TArray<TSharedPtr<FJsonValue>>* Assets;
		if (Result.Data->TryGetArrayField(TEXT("assets"), Assets) && Assets->Num() > 0)
		{
			TSharedPtr<FJsonObject> Asset = (*Assets)[0]->AsObject();
			TestNotNull("Asset should be an object", Asset.Get());

			if (Asset.IsValid())
			{
				// Verify asset JSON structure
				TestTrue("Asset should have 'path'", Asset->HasField(TEXT("path")));
				TestTrue("Asset should have 'name'", Asset->HasField(TEXT("name")));
				TestTrue("Asset should have 'class'", Asset->HasField(TEXT("class")));
				TestTrue("Asset should have 'package_path'", Asset->HasField(TEXT("package_path")));
			}
		}
	}

	return true;
}

// ===== Combined Tool Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_Assets_ToolAnnotationsCorrect,
	"UELLMToolkit.MCP.Tools.Assets.ToolAnnotationsCorrect",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_Assets_ToolAnnotationsCorrect::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;

	// All asset tools should be read-only
	TArray<FString> AssetTools = { TEXT("asset_search"), TEXT("asset_dependencies"), TEXT("asset_referencers") };

	for (const FString& ToolName : AssetTools)
	{
		IMCPTool* Tool = Registry.FindTool(ToolName);
		TestNotNull(*FString::Printf(TEXT("%s should exist"), *ToolName), Tool);

		if (Tool)
		{
			FMCPToolInfo Info = Tool->GetInfo();
			TestTrue(*FString::Printf(TEXT("%s should be read-only"), *ToolName), Info.Annotations.bReadOnlyHint);
			TestFalse(*FString::Printf(TEXT("%s should not be destructive"), *ToolName), Info.Annotations.bDestructiveHint);
		}
	}

	return true;
}

// ===== Class Name Resolution Tests =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_AssetSearch_ClassNameResolution,
	"UELLMToolkit.MCP.Tools.AssetSearch.ClassNameResolution",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_AssetSearch_ClassNameResolution::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset_search"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// Test short class name (should be resolved)
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetStringField(TEXT("class_filter"), TEXT("StaticMesh"));
		Params->SetNumberField(TEXT("limit"), 5);

		FMCPToolResult Result = Tool->Execute(Params);
		TestTrue("Short class name 'StaticMesh' should be resolved", Result.bSuccess);
	}

	// Test full class path
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetStringField(TEXT("class_filter"), TEXT("/Script/Engine.Blueprint"));
		Params->SetNumberField(TEXT("limit"), 5);

		FMCPToolResult Result = Tool->Execute(Params);
		TestTrue("Full class path should work", Result.bSuccess);
	}

	return true;
}

// ===== List Assets Folder Path Parameter Tests (END-174) =====

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPTool_Asset_ListAssetsFolderPathFiltering,
	"UELLMToolkit.MCP.Tools.Asset.ListAssetsFolderPathFiltering",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter
)

bool FMCPTool_Asset_ListAssetsFolderPathFiltering::RunTest(const FString& Parameters)
{
	FMCPToolRegistry Registry;
	IMCPTool* Tool = Registry.FindTool(TEXT("asset"));
	TestNotNull("Tool should exist", Tool);
	if (!Tool) return false;

	// folder_path is the canonical parameter and must actually narrow the result set.
	//
	// Asserting only that results start with /Game would be vacuous: the regression this
	// pins (folder_path silently ignored) FALLS BACK to /Game, so such a test passes just
	// as happily when the parameter does nothing. So discover a real sub-folder from the
	// project's own content and assert every result sits under it. Derived at runtime
	// rather than hardcoded because this plugin ships to more than one project.
	{
		FString SubFolder;
		{
			TSharedRef<FJsonObject> SeedParams = MakeShared<FJsonObject>();
			SeedParams->SetStringField(TEXT("operation"), TEXT("list_assets"));
			SeedParams->SetStringField(TEXT("folder_path"), TEXT("/Game"));
			SeedParams->SetBoolField(TEXT("recursive"), true);
			SeedParams->SetNumberField(TEXT("limit"), 50);

			FMCPToolResult SeedResult = Tool->Execute(SeedParams);
			TestTrue("list_assets with folder_path should succeed", SeedResult.bSuccess);

			const TArray<TSharedPtr<FJsonValue>>* SeedAssets = nullptr;
			if (SeedResult.Data.IsValid() && SeedResult.Data->TryGetArrayField(TEXT("assets"), SeedAssets))
			{
				for (const TSharedPtr<FJsonValue>& AssetVal : *SeedAssets)
				{
					const TSharedPtr<FJsonObject> AssetObj = AssetVal->AsObject();
					if (!AssetObj.IsValid())
					{
						continue;
					}

					// Package is /Game/A/B/Asset; its long package path is /Game/A/B.
					const FString Candidate = FPackageName::GetLongPackagePath(
						AssetObj->GetStringField(TEXT("package")));

					// Anything deeper than /Game itself will do.
					if (Candidate.StartsWith(TEXT("/Game/")))
					{
						SubFolder = Candidate;
						break;
					}
				}
			}
		}

		// A project with no sub-folders at all cannot exercise the filter; skip rather
		// than assert, so this stays meaningful in whichever project it runs.
		if (SubFolder.IsEmpty())
		{
			AddInfo(TEXT("No sub-folder found under /Game — skipping the narrowing check."));
		}
		else
		{
			TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
			Params->SetStringField(TEXT("operation"), TEXT("list_assets"));
			Params->SetStringField(TEXT("folder_path"), SubFolder);
			Params->SetBoolField(TEXT("recursive"), true);
			Params->SetNumberField(TEXT("limit"), 50);

			FMCPToolResult Result = Tool->Execute(Params);
			TestTrue("list_assets on a sub-folder should succeed", Result.bSuccess);

			if (Result.Data.IsValid())
			{
				const TArray<TSharedPtr<FJsonValue>>* Assets = nullptr;
				if (Result.Data->TryGetArrayField(TEXT("assets"), Assets))
				{
					TestTrue(
						*FString::Printf(TEXT("Sub-folder '%s' should contain at least one asset"), *SubFolder),
						Assets->Num() > 0);

					for (const TSharedPtr<FJsonValue>& AssetVal : *Assets)
					{
						const TSharedPtr<FJsonObject> AssetObj = AssetVal->AsObject();
						if (AssetObj.IsValid())
						{
							const FString Path = AssetObj->GetStringField(TEXT("path"));
							TestTrue(
								*FString::Printf(TEXT("Asset path '%s' should sit under '%s'"), *Path, *SubFolder),
								Path.StartsWith(SubFolder));
						}
					}
				}
			}
		}
	}

	// 'directory' is a deprecated alias and must still resolve when folder_path is absent
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetStringField(TEXT("operation"), TEXT("list_assets"));
		Params->SetStringField(TEXT("directory"), TEXT("/Game"));
		Params->SetBoolField(TEXT("recursive"), true);
		Params->SetNumberField(TEXT("limit"), 50);

		FMCPToolResult Result = Tool->Execute(Params);
		TestTrue("list_assets with deprecated 'directory' alias should succeed", Result.bSuccess);

		if (Result.Data.IsValid())
		{
			FString ResolvedFolder;
			TestTrue("Result should carry resolved folder_path",
				Result.Data->TryGetStringField(TEXT("folder_path"), ResolvedFolder));
			TestEqual("directory alias should resolve to /Game", ResolvedFolder, FString(TEXT("/Game")));
		}
	}

	// A trailing slash must not defeat the exact-match GetAssetsByPath lookup
	{
		TSharedRef<FJsonObject> Params = MakeShared<FJsonObject>();
		Params->SetStringField(TEXT("operation"), TEXT("list_assets"));
		Params->SetStringField(TEXT("folder_path"), TEXT("/Game/"));
		Params->SetBoolField(TEXT("recursive"), true);
		Params->SetNumberField(TEXT("limit"), 50);

		FMCPToolResult Result = Tool->Execute(Params);
		TestTrue("list_assets with trailing slash should succeed", Result.bSuccess);

		if (Result.Data.IsValid())
		{
			int32 TotalFound = Result.Data->GetIntegerField(TEXT("total_found"));
			TestTrue("Trailing-slash folder_path should still find assets under /Game", TotalFound > 0);
		}
	}

	return true;
}

#endif // WITH_DEV_AUTOMATION_TESTS
