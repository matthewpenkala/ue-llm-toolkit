#include "MCPTool_AssetAudit.h"

#include "AssetRegistry/ARFilter.h"
#include "AssetRegistry/IAssetRegistry.h"
#include "Misc/PackageName.h"
#include "Misc/PackagePath.h"
#include "Runtime/Launch/Resources/Version.h"
#include "UObject/PackageResourceManager.h"

namespace
{
	using namespace UE::AssetRegistry;

	constexpr int32 DefaultPackageLimit = 20;
	constexpr int32 MaxPackageLimit = 100;
	constexpr int32 DefaultDependencyLimit = 40;
	constexpr int32 MaxDependencyLimit = 200;
	constexpr int32 MaxEdgesPerRequest = 4000;

	struct FAuditQuery
	{
		FString FolderPath;
		FString PackagePath;
		FString AfterPackage;
		int32 PackageLimit = DefaultPackageLimit;
		int32 DependencyLimit = DefaultDependencyLimit;
		bool bRecursive = true;
		bool bIncludeSoft = false;
	};

	bool ReadOptionalString(const FJsonObject& Params, const TCHAR* Key, FString& Out)
	{
		const TSharedPtr<FJsonValue> Value = Params.TryGetField(Key);
		return !Value || (Value->Type == EJson::String && Value->TryGetString(Out) && !Out.IsEmpty());
	}

	bool ReadOptionalBool(const FJsonObject& Params, const TCHAR* Key, bool& Out)
	{
		const TSharedPtr<FJsonValue> Value = Params.TryGetField(Key);
		return !Value || (Value->Type == EJson::Boolean && Value->TryGetBool(Out));
	}

	bool ReadLimit(const FJsonObject& Params, const TCHAR* Key, int32 Maximum, int32& Out)
	{
		const TSharedPtr<FJsonValue> Value = Params.TryGetField(Key);
		if (!Value)
		{
			return true;
		}
		double Number = 0.0;
		if (Value->Type != EJson::Number || !Value->TryGetNumber(Number)
			|| !FMath::IsFinite(Number) || Number < 1 || Number > Maximum || FMath::FloorToDouble(Number) != Number)
		{
			return false;
		}
		Out = static_cast<int32>(Number);
		return true;
	}

	bool IsMountedContentPackage(const FString& PackageName)
	{
		return PackageName.Len() < NAME_SIZE
			&& !FPackageName::IsScriptPackage(PackageName)
			&& !FPackageName::IsMemoryPackage(PackageName)
			&& FPackageName::IsValidLongPackageName(PackageName, /*bIncludeReadOnlyRoots=*/true)
			&& !FPackageName::GetPackageMountPoint(PackageName).IsNone();
	}

	FString ParseQuery(const FJsonObject& Params, FAuditQuery& Query)
	{
		if (!ReadOptionalString(Params, TEXT("folder_path"), Query.FolderPath)
			|| !ReadOptionalString(Params, TEXT("package_path"), Query.PackagePath)
			|| !ReadOptionalString(Params, TEXT("after_package"), Query.AfterPackage))
		{
			return TEXT("folder_path, package_path, and after_package must be nonempty strings when provided");
		}
		if (Query.FolderPath.IsEmpty() == Query.PackagePath.IsEmpty())
		{
			return TEXT("Provide either folder_path or package_path");
		}
		if (!ReadOptionalBool(Params, TEXT("recursive"), Query.bRecursive)
			|| !ReadOptionalBool(Params, TEXT("include_soft"), Query.bIncludeSoft))
		{
			return TEXT("recursive and include_soft must be booleans");
		}
		if (!ReadLimit(Params, TEXT("limit"), MaxPackageLimit, Query.PackageLimit))
		{
			return FString::Printf(TEXT("limit must be an integer from 1 to %d"), MaxPackageLimit);
		}
		if (!ReadLimit(Params, TEXT("dependency_limit"), MaxDependencyLimit, Query.DependencyLimit))
		{
			return FString::Printf(TEXT("dependency_limit must be an integer from 1 to %d"), MaxDependencyLimit);
		}
		if (!Query.PackagePath.IsEmpty())
		{
			if (!IsMountedContentPackage(Query.PackagePath))
			{
				return TEXT("package_path must be a mounted long package name such as /Game/Maps/Main");
			}
			if (!Query.AfterPackage.IsEmpty())
			{
				return TEXT("after_package is only available for folder audits");
			}
			Query.PackageLimit = 1;
			return FString();
		}

		Query.FolderPath.RemoveFromEnd(TEXT("/"));
		const FString FolderProbe = Query.FolderPath / TEXT("AuditPathProbe");
		if (Query.FolderPath.EndsWith(TEXT("/")) || !IsMountedContentPackage(FolderProbe))
		{
			return TEXT("folder_path must be a mounted content path such as /Game/Maps");
		}
		if (!Query.AfterPackage.IsEmpty())
		{
			if (!IsMountedContentPackage(Query.AfterPackage))
			{
				return TEXT("after_package must be a package within the audited folder");
			}
			const FString CursorFolder = FPackageName::GetLongPackagePath(Query.AfterPackage);
			const bool bInScope = CursorFolder.Equals(Query.FolderPath, ESearchCase::IgnoreCase)
				|| (Query.bRecursive && CursorFolder.StartsWith(Query.FolderPath + TEXT("/")));
			if (!bInScope)
			{
				return TEXT("after_package must be a package within the audited folder");
			}
		}
		if (Query.PackageLimit * Query.DependencyLimit > MaxEdgesPerRequest)
		{
			return FString::Printf(TEXT("limit times dependency_limit must be %d or less"), MaxEdgesPerRequest);
		}
		return FString();
	}

	struct FPackagePage
	{
		TArray<FName> Packages;
		TMap<FName, bool> ContainsRedirector;
		bool bHasMore = false;
	};

	bool CollectPackages(const IAssetRegistry& Registry, const FAuditQuery& Query, FPackagePage& Out)
	{
		if (!Query.PackagePath.IsEmpty())
		{
			const FName Package(*Query.PackagePath);
			TArray<FAssetData> Assets;
			Registry.GetAssetsByPackageName(Package, Assets, /*bIncludeOnlyOnDiskAssets=*/true);
			Out.Packages.Add(Package);
			Out.ContainsRedirector.Add(Package, Assets.ContainsByPredicate([](const FAssetData& Asset)
			{
				return Asset.IsRedirector();
			}));
			return true;
		}

		FARFilter Filter;
		Filter.PackagePaths.Add(FName(*Query.FolderPath));
		Filter.bRecursivePaths = Query.bRecursive;
		Filter.bIncludeOnlyOnDiskAssets = true;
		const FName After(*Query.AfterPackage);
		const auto LexicalLess = [](FName A, FName B) { return A.LexicalLess(B); };
		const auto LaterFirst = [LexicalLess](FName A, FName B) { return LexicalLess(B, A); };

		// Registry enumeration order is unspecified. Keep a max-heap of the next page only.
		const bool bEnumerated = Registry.EnumerateAssets(Filter, [&](const FAssetData& Asset)
		{
			const FName Package = Asset.PackageName;
			if (!After.IsNone() && !LexicalLess(After, Package))
			{
				return true;
			}
			if (bool* bRedirector = Out.ContainsRedirector.Find(Package))
			{
				*bRedirector |= Asset.IsRedirector();
				return true;
			}
			if (Out.Packages.Num() == Query.PackageLimit)
			{
				Out.bHasMore = true;
				if (!LexicalLess(Package, Out.Packages.HeapTop()))
				{
					return true;
				}
				FName Removed;
				Out.Packages.HeapPop(Removed, LaterFirst, EAllowShrinking::No);
				Out.ContainsRedirector.Remove(Removed);
			}
			Out.Packages.HeapPush(Package, LaterFirst);
			Out.ContainsRedirector.Add(Package, Asset.IsRedirector());
			return true;
		});
		Out.Packages.Sort(LexicalLess);
		return bEnumerated;
	}

	enum class EPackageAvailability : uint8
	{
		Present,
		Missing,
		Unmounted
	};

	EPackageAvailability ProbePackage(FName Name)
	{
		FPackagePath Path;
		if (!FPackagePath::TryFromPackageName(Name, Path) || !Path.IsMountedPath())
		{
			return EPackageAvailability::Unmounted;
		}
		// A stale registry entry may outlive a removed file. Query the package resource manager first.
		if (IPackageResourceManager::Get().DoesPackageExist(Path)
			|| FPackageName::DoesPackageExistEx(Path, FPackageName::EPackageLocationFilter::IoDispatcher)
				!= FPackageName::EPackageLocationFilter::None)
		{
			return EPackageAvailability::Present;
		}
		return EPackageAvailability::Missing;
	}

	const TCHAR* AvailabilityName(EPackageAvailability Availability)
	{
		switch (Availability)
		{
		case EPackageAvailability::Present: return TEXT("available");
		case EPackageAvailability::Missing: return TEXT("missing_on_disk");
		default: return TEXT("unmounted");
		}
	}

	bool IsHard(const FAssetDependency& Dependency)
	{
		return EnumHasAnyFlags(Dependency.Properties, EDependencyProperty::Hard);
	}

	bool IsRegistryGathering(const IAssetRegistry& Registry)
	{
#if ENGINE_MAJOR_VERSION == 5 && ENGINE_MINOR_VERSION < 7
		return Registry.IsLoadingAssets();
#else
		return Registry.IsGathering();
#endif
	}
}

FMCPToolInfo FMCPTool_AssetAudit::GetInfo() const
{
	FMCPToolInfo Info;
	Info.Name = TEXT("asset_audit");
	Info.Description = TEXT(
		"Audit saved Unreal packages without loading assets. Provide folder_path or package_path. "
		"Reports redirector packages and direct hard dependencies missing from mounted package storage. "
		"Use next_after_package for the next folder page. Check registry_gathering and dependencies_truncated for incomplete results. "
		"Dependency edges record hard, game and build flags. Engine script packages are excluded.");
	Info.Parameters = {
		FMCPToolParameter(TEXT("folder_path"), TEXT("string"), TEXT("Mounted folder such as /Game/Maps"), false),
		FMCPToolParameter(TEXT("package_path"), TEXT("string"), TEXT("One long package name such as /Game/Maps/Main"), false),
		FMCPToolParameter(TEXT("recursive"), TEXT("boolean"), TEXT("Include subfolders"), false, TEXT("true")),
		FMCPToolParameter(TEXT("after_package"), TEXT("string"), TEXT("Resume after this package in a folder audit"), false),
		FMCPToolParameter(TEXT("include_soft"), TEXT("boolean"), TEXT("Include soft edges as well as hard edges"), false, TEXT("false")),
		FMCPToolParameter(TEXT("limit"), TEXT("number"), TEXT("Folder packages per page (1-100)"), false, TEXT("20")),
		FMCPToolParameter(TEXT("dependency_limit"), TEXT("number"), TEXT("Edges per package (1-200); limit times dependency_limit cannot exceed 4000"), false, TEXT("40"))
	};
	Info.Annotations = FMCPToolAnnotations::ReadOnly();
	return Info;
}

FMCPToolResult FMCPTool_AssetAudit::Execute(const TSharedRef<FJsonObject>& Params)
{
	FAuditQuery Query;
	if (const FString Error = ParseQuery(*Params, Query); !Error.IsEmpty())
	{
		return FMCPToolResult::Error(Error);
	}

	const IAssetRegistry& Registry = IAssetRegistry::GetChecked();
	const bool bRegistryWasGathering = IsRegistryGathering(Registry);
	FPackagePage Page;
	if (!CollectPackages(Registry, Query, Page))
	{
		return FMCPToolResult::Error(TEXT("The Asset Registry could not enumerate the requested folder"));
	}

	const FDependencyQuery DependencyQuery = Query.bIncludeSoft
		? FDependencyQuery() : FDependencyQuery(EDependencyQuery::Hard);
	TArray<TSharedPtr<FJsonValue>> PackageResults;
	TMap<FName, EPackageAvailability> PackageAvailability;
	int32 RedirectorPackages = 0;
	int32 MissingHardEdges = 0;
	int32 TruncatedPackages = 0;
	auto CheckAvailability = [&PackageAvailability](FName Package)
	{
		if (const EPackageAvailability* Existing = PackageAvailability.Find(Package))
		{
			return *Existing;
		}
		return PackageAvailability.Add(Package, ProbePackage(Package));
	};
	for (const FName Package : Page.Packages)
	{
		const bool bRedirector = Page.ContainsRedirector.FindRef(Package);
		RedirectorPackages += bRedirector ? 1 : 0;
		TArray<FAssetDependency> Dependencies;
		const bool bHasDependencyRecord = Registry.GetDependencies(
			FAssetIdentifier(Package), Dependencies, EDependencyCategory::Package, DependencyQuery);
		Dependencies.RemoveAll([Package](const FAssetDependency& Dependency)
		{
			const FName Target = Dependency.AssetId.PackageName;
			return Target.IsNone() || Target == Package || FPackageName::IsScriptPackage(Target.ToString());
		});
		Dependencies.Sort([](const FAssetDependency& A, const FAssetDependency& B)
		{
			return IsHard(A) != IsHard(B) ? IsHard(A) : A.LexicalLess(B);
		});
		const int32 EdgeCount = FMath::Min(Dependencies.Num(), Query.DependencyLimit);
		const bool bDependenciesTruncated = EdgeCount < Dependencies.Num();
		TruncatedPackages += bDependenciesTruncated ? 1 : 0;
		TArray<TSharedPtr<FJsonValue>> Edges;
		for (int32 Index = 0; Index < EdgeCount; ++Index)
		{
			const FAssetDependency& Dependency = Dependencies[Index];
			const EPackageAvailability Availability = CheckAvailability(Dependency.AssetId.PackageName);
			const bool bHard = IsHard(Dependency);
			MissingHardEdges += bHard && Availability == EPackageAvailability::Missing ? 1 : 0;
			TSharedRef<FJsonObject> Edge = MakeShared<FJsonObject>();
			Edge->SetStringField(TEXT("package"), Dependency.AssetId.PackageName.ToString());
			Edge->SetBoolField(TEXT("hard"), bHard);
			Edge->SetBoolField(TEXT("game"), EnumHasAnyFlags(Dependency.Properties, EDependencyProperty::Game));
			Edge->SetBoolField(TEXT("build"), EnumHasAnyFlags(Dependency.Properties, EDependencyProperty::Build));
			Edge->SetStringField(TEXT("availability"), AvailabilityName(Availability));
			Edges.Add(MakeShared<FJsonValueObject>(Edge));
		}
		TSharedRef<FJsonObject> Result = MakeShared<FJsonObject>();
		Result->SetStringField(TEXT("package"), Package.ToString());
		Result->SetStringField(TEXT("availability"), AvailabilityName(CheckAvailability(Package)));
		Result->SetBoolField(TEXT("contains_redirector"), bRedirector);
		Result->SetBoolField(TEXT("has_dependency_record"), bHasDependencyRecord);
		Result->SetNumberField(TEXT("dependency_count"), Dependencies.Num());
		Result->SetBoolField(TEXT("dependencies_truncated"), bDependenciesTruncated);
		Result->SetArrayField(TEXT("dependencies"), MoveTemp(Edges));
		PackageResults.Add(MakeShared<FJsonValueObject>(Result));
	}

	TSharedRef<FJsonObject> Data = MakeShared<FJsonObject>();
	Data->SetStringField(TEXT("scope"), Query.PackagePath.IsEmpty() ? Query.FolderPath : Query.PackagePath);
	Data->SetBoolField(TEXT("registry_gathering"), bRegistryWasGathering || IsRegistryGathering(Registry));
	Data->SetNumberField(TEXT("package_count"), PackageResults.Num());
	Data->SetNumberField(TEXT("redirector_package_count"), RedirectorPackages);
	Data->SetNumberField(TEXT("missing_hard_edge_count"), MissingHardEdges);
	Data->SetNumberField(TEXT("truncated_package_count"), TruncatedPackages);
	Data->SetBoolField(TEXT("has_more_packages"), Page.bHasMore);
	if (Page.bHasMore)
	{
		Data->SetStringField(TEXT("next_after_package"), Page.Packages.Last().ToString());
	}
	Data->SetArrayField(TEXT("packages"), MoveTemp(PackageResults));
	return FMCPToolResult::Success(FString::Printf(TEXT("Audited %d package(s)"), Page.Packages.Num()), Data);
}
