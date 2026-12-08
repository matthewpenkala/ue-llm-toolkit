// Copyright Natali Caggiano. All Rights Reserved.

#include "MCPTool_AssetReferencePath.h"
#include "MCPAssetPackageRegistry.h"

#include "Misc/CommandLine.h"
#include "Misc/Parse.h"

namespace
{
	using namespace UE::AssetRegistry;
	using namespace MCPAssetPackageRegistry;

	constexpr int32 MaxDepth = 32;
	constexpr int32 MaxPackages = 512;
	constexpr int32 MaxEdges = 8192;

	struct FSearchOptions
	{
		int32 Depth = 8;
		int32 Packages = 128;
		int32 Edges = 2048;
		bool bIncludeSoft = false;
	};

	struct FPathNode
	{
		FName Package;
		int32 ParentIndex = INDEX_NONE;
		int32 Depth = 0;
		EDependencyProperty EdgeProperties = EDependencyProperty::None;
	};

	struct FSearchResult
	{
		TArray<FPathNode> Path;
		int32 PackagesDiscovered = 1;
		int32 EdgesExamined = 0;
		int32 UnavailablePackages = 0;
		int32 MissingDependencyRecords = 0;
		bool bDepthLimited = false;
		bool bPackageLimited = false;
		bool bEdgeLimited = false;
	};

	bool ReadLimit(const FJsonObject& Params, const TCHAR* Key, int32 Maximum, int32& OutValue)
	{
		const TSharedPtr<FJsonValue> Value = Params.TryGetField(Key);
		if (!Value)
		{
			return true;
		}
		double Number;
		if (Value->Type != EJson::Number || !Value->TryGetNumber(Number) || !FMath::IsFinite(Number)
			|| Number < 1 || Number > Maximum || FMath::FloorToDouble(Number) != Number)
		{
			return false;
		}
		OutValue = static_cast<int32>(Number);
		return true;
	}

	bool ReadPackageName(const FJsonObject& Params, const TCHAR* Key, FName& OutPackage)
	{
		FString Name;
		const TSharedPtr<FJsonValue> Value = Params.TryGetField(Key);
		if (!Value || Value->Type != EJson::String || !Value->TryGetString(Name) || !IsMountedContentPackage(Name))
		{
			return false;
		}
		OutPackage = FName(*Name);
		return true;
	}

	bool IsDependencyGatheringEnabled(const TCHAR* CommandLine)
	{
		return !FParse::Param(CommandLine, TEXT("NoDependsGathering"))
			|| FParse::Param(CommandLine, TEXT("ForceDependsGathering"));
	}

	FSearchResult FindPath(FName From, FName To, const FSearchOptions& Options,
		TFunctionRef<bool(FName, TArray<FAssetDependency>&)> ReadDependencies,
		TFunctionRef<bool(FName)> IsAvailable)
	{
		FSearchResult Result;
		TArray<FPathNode> Nodes;
		Nodes.Add({From});
		TSet<FName> Discovered;
		Discovered.Add(From);
		int32 TargetIndex = From == To ? 0 : INDEX_NONE;

		// Process complete adjacent lists in FIFO order so the first witness is a shortest path.
		for (int32 Index = 0; Index < Nodes.Num() && TargetIndex == INDEX_NONE; ++Index)
		{
			const FPathNode Current = Nodes[Index];
			if (!IsAvailable(Current.Package))
			{
				++Result.UnavailablePackages;
				continue;
			}

			TArray<FAssetDependency> Dependencies;
			if (!ReadDependencies(Current.Package, Dependencies))
			{
				++Result.MissingDependencyRecords;
				continue;
			}
			// The registry materializes one adjacency list. Never sort or walk a list
			// that cannot fit the remaining inspection budget.
			if (Dependencies.Num() > Options.Edges - Result.EdgesExamined)
			{
				Result.bEdgeLimited = true;
				break;
			}
			Result.EdgesExamined += Dependencies.Num();
			Dependencies.RemoveAll([&Options](const FAssetDependency& Dependency)
			{
				const FName Package = Dependency.AssetId.PackageName;
				const FString PackageName = Package.ToString();
				return Package.IsNone() || FPackageName::IsScriptPackage(PackageName)
					|| FPackageName::IsMemoryPackage(PackageName) || (!Options.bIncludeSoft && !IsHard(Dependency));
			});
			Dependencies.Sort([](const FAssetDependency& A, const FAssetDependency& B)
			{
				if (A.AssetId.PackageName != B.AssetId.PackageName)
				{
					return A.AssetId.PackageName.LexicalLess(B.AssetId.PackageName);
				}
				if (IsHard(A) != IsHard(B))
				{
					return IsHard(A);
				}
				return static_cast<uint8>(A.Properties) > static_cast<uint8>(B.Properties);
			});
			for (const FAssetDependency& Dependency : Dependencies)
			{
				const FName Package = Dependency.AssetId.PackageName;
				if (Discovered.Contains(Package))
				{
					continue;
				}
				if (Current.Depth >= Options.Depth)
				{
					Result.bDepthLimited = true;
					continue;
				}
				if (Nodes.Num() >= Options.Packages)
				{
					Result.bPackageLimited = true;
					continue;
				}
				Discovered.Add(Package);
				const int32 NextIndex = Nodes.Add({Package, Index, Current.Depth + 1, Dependency.Properties});
				if (Package == To)
				{
					TargetIndex = NextIndex;
					break;
				}
			}
		}
		if (TargetIndex != INDEX_NONE)
		{
			Result.Path.SetNum(Nodes[TargetIndex].Depth + 1);
			for (int32 PathIndex = Result.Path.Num() - 1; PathIndex >= 0; --PathIndex)
			{
				Result.Path[PathIndex] = Nodes[TargetIndex];
				TargetIndex = Nodes[TargetIndex].ParentIndex;
			}
		}
		Result.PackagesDiscovered = Nodes.Num();
		return Result;
	}
}

FMCPToolInfo FMCPTool_AssetReferencePath::GetInfo() const
{
	FMCPToolInfo Info;
	Info.Name = TEXT("asset_reference_path");
	Info.Description = TEXT(
		"Find a shortest saved package dependency chain from one Unreal package to another without loading assets. "
		"Returns the path and typed edges even if the target file is missing. "
		"An incomplete search is distinct from no path in the examined registry.");
	Info.Parameters = {
		FMCPToolParameter(TEXT("from_package"), TEXT("string"), TEXT("Available long package name, e.g. /Game/Maps/Main"), true),
		FMCPToolParameter(TEXT("to_package"), TEXT("string"), TEXT("Long package name to find, e.g. /Game/Materials/M_Water"), true),
		FMCPToolParameter(TEXT("include_soft"), TEXT("boolean"), TEXT("Include soft dependencies as well as hard ones"), false, TEXT("false")),
		FMCPToolParameter(TEXT("max_depth"), TEXT("number"), TEXT("Maximum dependency hops (1–32)"), false, TEXT("8")),
		FMCPToolParameter(TEXT("max_packages"), TEXT("number"), TEXT("Maximum packages discovered, including the source (1–512)"), false, TEXT("128")),
		FMCPToolParameter(TEXT("max_edges"), TEXT("number"), TEXT("Maximum registry edges examined (1–8192)"), false, TEXT("2048"))
	};
	Info.Annotations = FMCPToolAnnotations::ReadOnly();
	return Info;
}

FMCPToolResult FMCPTool_AssetReferencePath::Execute(const TSharedRef<FJsonObject>& Params)
{
	FName From;
	FName To;
	if (!ReadPackageName(*Params, TEXT("from_package"), From) || !ReadPackageName(*Params, TEXT("to_package"), To))
	{
		return FMCPToolResult::Error(TEXT("from_package and to_package must be mounted long package names such as /Game/Maps/Main"));
	}

	FSearchOptions Options;
	if (!ReadLimit(*Params, TEXT("max_depth"), MaxDepth, Options.Depth)
		|| !ReadLimit(*Params, TEXT("max_packages"), MaxPackages, Options.Packages)
		|| !ReadLimit(*Params, TEXT("max_edges"), MaxEdges, Options.Edges))
	{
		return FMCPToolResult::Error(TEXT("max_depth, max_packages, and max_edges must be integers from 1 to 32, 512, and 8192 respectively"));
	}
	if (const TSharedPtr<FJsonValue> IncludeSoft = Params->TryGetField(TEXT("include_soft")))
	{
		if (IncludeSoft->Type != EJson::Boolean || !IncludeSoft->TryGetBool(Options.bIncludeSoft))
		{
			return FMCPToolResult::Error(TEXT("include_soft must be a boolean"));
		}
	}
	if (ProbePackage(From) != EPackageAvailability::Available)
	{
		return FMCPToolResult::Error(FString::Printf(TEXT("Source package is not available on disk: %s"), *From.ToString()));
	}

	const IAssetRegistry& Registry = IAssetRegistry::GetChecked();
	const bool bSearchAllRequestedBefore = Registry.IsSearchAllAssets();
	const bool bWasGathering = IsRegistryGathering(Registry);
	const bool bDependencyGatheringEnabled = IsDependencyGatheringEnabled(FCommandLine::Get());
	const FDependencyQuery Query = Options.bIncludeSoft ? FDependencyQuery() : FDependencyQuery(EDependencyQuery::Hard);
	const FSearchResult Search = FindPath(From, To, Options,
		[&Registry, &Query](FName Package, TArray<FAssetDependency>& Dependencies)
		{
			// A node can exist solely because another package refers to it. Check that
			// the registry has indexed the package itself before trusting its adjacency.
			return Registry.GetAssetPackageDataCopy(Package).IsSet()
				&& Registry.GetDependencies(FAssetIdentifier(Package), Dependencies, EDependencyCategory::Package, Query);
		}, [](FName Package)
		{
			return ProbePackage(Package) == EPackageAvailability::Available;
		});

	const bool bGathering = bWasGathering || IsRegistryGathering(Registry);
	const bool bSearchAllRequested = bSearchAllRequestedBefore && Registry.IsSearchAllAssets();
	const bool bIncomplete = bGathering || !bSearchAllRequested || !bDependencyGatheringEnabled
		|| Search.bDepthLimited || Search.bPackageLimited || Search.bEdgeLimited
		|| Search.UnavailablePackages > 0 || Search.MissingDependencyRecords > 0;
	const bool bFound = !Search.Path.IsEmpty();

	TArray<TSharedPtr<FJsonValue>> Limits;
	if (Search.bDepthLimited) Limits.Add(MakeShared<FJsonValueString>(TEXT("max_depth")));
	if (Search.bPackageLimited) Limits.Add(MakeShared<FJsonValueString>(TEXT("max_packages")));
	if (Search.bEdgeLimited) Limits.Add(MakeShared<FJsonValueString>(TEXT("max_edges")));

	TArray<TSharedPtr<FJsonValue>> Path;
	TArray<TSharedPtr<FJsonValue>> Edges;
	for (int32 Index = 0; Index < Search.Path.Num(); ++Index)
	{
		const FPathNode& Node = Search.Path[Index];
		Path.Add(MakeShared<FJsonValueString>(Node.Package.ToString()));
		if (Index > 0)
		{
			const TSharedRef<FJsonObject> Edge = MakeShared<FJsonObject>();
			Edge->SetStringField(TEXT("from"), Search.Path[Index - 1].Package.ToString());
			Edge->SetStringField(TEXT("to"), Node.Package.ToString());
			Edge->SetBoolField(TEXT("hard"), EnumHasAnyFlags(Node.EdgeProperties, EDependencyProperty::Hard));
			Edge->SetBoolField(TEXT("game"), EnumHasAnyFlags(Node.EdgeProperties, EDependencyProperty::Game));
			Edge->SetBoolField(TEXT("build"), EnumHasAnyFlags(Node.EdgeProperties, EDependencyProperty::Build));
			Edges.Add(MakeShared<FJsonValueObject>(Edge));
		}
	}

	const TSharedRef<FJsonObject> Data = MakeShared<FJsonObject>();
	Data->SetStringField(TEXT("status"), bFound ? TEXT("found") : bIncomplete ? TEXT("incomplete") : TEXT("not_found"));
	Data->SetStringField(TEXT("from_package"), From.ToString());
	Data->SetStringField(TEXT("to_package"), To.ToString());
	Data->SetStringField(TEXT("target_availability"), AvailabilityName(ProbePackage(To)));
	Data->SetBoolField(TEXT("include_soft"), Options.bIncludeSoft);
	Data->SetBoolField(TEXT("registry_gathering"), bGathering);
	Data->SetBoolField(TEXT("registry_search_all_requested"), bSearchAllRequested);
	Data->SetBoolField(TEXT("dependency_gathering_enabled"), bDependencyGatheringEnabled);
	Data->SetBoolField(TEXT("shortest_path_confirmed"), bFound && !bIncomplete);
	Data->SetNumberField(TEXT("packages_discovered"), Search.PackagesDiscovered);
	Data->SetNumberField(TEXT("edges_examined"), Search.EdgesExamined);
	Data->SetNumberField(TEXT("unavailable_packages"), Search.UnavailablePackages);
	Data->SetNumberField(TEXT("missing_dependency_records"), Search.MissingDependencyRecords);
	Data->SetArrayField(TEXT("limits_reached"), MoveTemp(Limits));
	Data->SetArrayField(TEXT("path"), MoveTemp(Path));
	Data->SetArrayField(TEXT("edges"), MoveTemp(Edges));
	const FString Message = bFound
		? FString::Printf(TEXT("Found a saved package path with %d hop(s)"), Search.Path.Num() - 1)
		: bIncomplete ? TEXT("No path found in the incomplete search") : TEXT("No path found in the saved package graph");
	return FMCPToolResult::Success(Message, Data);
}


#if WITH_DEV_AUTOMATION_TESTS

#include "Misc/AutomationTest.h"

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
	FMCPAssetReferencePathSearch,
	"UELLMToolkit.MCP.Tools.AssetReferencePath.Search",
	EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)

bool FMCPAssetReferencePathSearch::RunTest(const FString& Parameters)
{
	TestTrue(TEXT("The editor gathers dependencies by default"), IsDependencyGatheringEnabled(TEXT("")));
	TestFalse(TEXT("Unreal can explicitly skip gathering dependencies"),
		IsDependencyGatheringEnabled(TEXT("-NoDependsGathering")));
	TestTrue(TEXT("Force takes precedence over the dependency gathering opt-out"),
		IsDependencyGatheringEnabled(TEXT("-ForceDependsGathering -NoDependsGathering")));

	const FName Root(TEXT("/Game/Graph/Root"));
	const FName A(TEXT("/Game/Graph/A"));
	const FName B(TEXT("/Game/Graph/B"));
	const FName Target(TEXT("/Game/Graph/Target"));
	const FName Other(TEXT("/Game/Graph/Disconnected"));
	const auto Hard = EDependencyProperty::Hard;
	const auto Edge = [](FName Package, EDependencyProperty Properties)
	{
		return FAssetDependency{FAssetIdentifier(Package), EDependencyCategory::Package, Properties};
	};
	TMap<FName, TArray<FAssetDependency>> Graph;
	Graph.FindOrAdd(Root) = {Edge(B, Hard), Edge(Target, EDependencyProperty::Game), Edge(A, Hard)};
	Graph.FindOrAdd(A) = {Edge(Root, Hard), Edge(Target, Hard | EDependencyProperty::Build)};
	Graph.FindOrAdd(B) = {Edge(Target, Hard)};
	const auto Read = [&Graph](FName Package, TArray<FAssetDependency>& Out)
	{
		if (const auto* Dependencies = Graph.Find(Package))
		{
			Out = *Dependencies;
		}
		return true;
	};
	const auto Available = [](FName) { return true; };

	FSearchOptions Options;
	const FSearchResult HardPath = FindPath(Root, Target, Options, Read, Available);
	if (TestEqual(TEXT("The hard path has three nodes"), HardPath.Path.Num(), 3))
	{
		TestEqual(TEXT("Lexical tie-breaking picks A"), HardPath.Path[1].Package.ToString(), A.ToString());
		TestTrue(TEXT("The selected target edge retains its build flag"),
			EnumHasAnyFlags(HardPath.Path[2].EdgeProperties, EDependencyProperty::Build));
	}
	TestTrue(TEXT("Cycles do not prevent a complete negative result"),
		FindPath(Root, Other, Options, Read, Available).Path.IsEmpty());
	Options.bIncludeSoft = true;
	const FSearchResult SoftPath = FindPath(Root, Target, Options, Read, Available);
	if (TestEqual(TEXT("Allowing soft references finds the direct path"), SoftPath.Path.Num(), 2))
	{
		TestFalse(TEXT("The direct edge is explicitly soft"),
			EnumHasAnyFlags(SoftPath.Path[1].EdgeProperties, Hard));
	}

	Options = FSearchOptions();
	Options.Depth = 1;
	const FSearchResult Depth = FindPath(Root, Target, Options, Read, Available);
	TestTrue(TEXT("Unvisited edges at the depth bound report incomplete coverage"),
		Depth.Path.IsEmpty() && Depth.bDepthLimited);

	Options = FSearchOptions();
	Options.Packages = 1;
	const FSearchResult Packages = FindPath(Root, Target, Options, Read, Available);
	TestTrue(TEXT("The package cap includes the source"), Packages.bPackageLimited && Packages.PackagesDiscovered == 1);

	Options = FSearchOptions();
	Options.Edges = 2;
	const FSearchResult Edges = FindPath(Root, Target, Options, Read, Available);
	TestTrue(TEXT("A too-wide adjacency is not partially inspected"), Edges.bEdgeLimited && Edges.EdgesExamined == 0);

	const auto Unavailable = [A, B](FName Package) { return Package != A && Package != B; };
	Options = FSearchOptions();
	const FSearchResult Missing = FindPath(Root, Target, Options, Read, Unavailable);
	TestTrue(TEXT("Missing intermediates are not used as witnesses"),
		Missing.Path.IsEmpty() && Missing.UnavailablePackages == 2);
	return true;
}

#endif
