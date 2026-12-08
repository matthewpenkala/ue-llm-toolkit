#pragma once

#include "AssetRegistry/IAssetRegistry.h"
#include "Misc/PackageName.h"
#include "Misc/PackagePath.h"
#include "Runtime/Launch/Resources/Version.h"
#include "UObject/PackageResourceManager.h"

namespace MCPAssetPackageRegistry
{
	enum class EPackageAvailability : uint8
	{
		Available,
		MissingOnDisk,
		Unmounted
	};

	inline bool IsMountedContentPackage(const FString& Name)
	{
		return Name.Len() < NAME_SIZE
			&& !FPackageName::IsScriptPackage(Name)
			&& !FPackageName::IsMemoryPackage(Name)
			&& FPackageName::IsValidLongPackageName(Name, /*bIncludeReadOnlyRoots=*/true)
			&& !FPackageName::GetPackageMountPoint(Name).IsNone();
	}

	inline EPackageAvailability ProbePackage(FName Name)
	{
		FPackagePath Path;
		if (!FPackagePath::TryFromPackageName(Name, Path) || !Path.IsMountedPath())
		{
			return EPackageAvailability::Unmounted;
		}
		// Registry records can outlive files. Check mounted resource storage directly.
		return IPackageResourceManager::Get().DoesPackageExist(Path)
			|| FPackageName::DoesPackageExistEx(Path, FPackageName::EPackageLocationFilter::IoDispatcher)
				!= FPackageName::EPackageLocationFilter::None
			? EPackageAvailability::Available : EPackageAvailability::MissingOnDisk;
	}

	inline const TCHAR* AvailabilityName(EPackageAvailability Availability)
	{
		switch (Availability)
		{
		case EPackageAvailability::Available: return TEXT("available");
		case EPackageAvailability::MissingOnDisk: return TEXT("missing_on_disk");
		default: return TEXT("unmounted");
		}
	}

	inline bool IsHard(const FAssetDependency& Dependency)
	{
		return EnumHasAnyFlags(Dependency.Properties, UE::AssetRegistry::EDependencyProperty::Hard);
	}

	inline bool IsRegistryGathering(const IAssetRegistry& Registry)
	{
#if ENGINE_MAJOR_VERSION == 5 && ENGINE_MINOR_VERSION < 7
		return Registry.IsLoadingAssets();
#else
		return Registry.IsGathering();
#endif
	}
}
