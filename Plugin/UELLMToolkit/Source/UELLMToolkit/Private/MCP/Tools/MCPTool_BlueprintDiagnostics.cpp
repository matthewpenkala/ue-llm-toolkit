#include "MCPTool_BlueprintDiagnostics.h"

#include "BlueprintLoader.h"
#include "Dom/JsonValue.h"
#include "Editor.h"
#include "Misc/PackageName.h"

namespace
{
	constexpr int32 MaxAssets = 16;
	constexpr int32 DefaultMessageLimit = 15;
	constexpr int32 MaxMessageLimit = 40;
	constexpr int32 MaxMessageChars = 512;

	bool NormalizePath(const FString& Path, FString& CanonicalPath)
	{
		const FString TrimmedPath = Path.TrimStartAndEnd();
		FString Error;
		if (!TrimmedPath.StartsWith(TEXT("/Game/")) ||
			!FBlueprintLoader::ValidateBlueprintPath(TrimmedPath, Error) ||
			TrimmedPath.Contains(TEXT(":")))
		{
			return false;
		}
		if (TrimmedPath.Contains(TEXT(".")))
		{
			CanonicalPath = TrimmedPath;
		}
		else
		{
			if (!FPackageName::IsValidLongPackageName(TrimmedPath))
			{
				return false;
			}
			CanonicalPath = TrimmedPath + TEXT(".") + FPackageName::GetShortName(TrimmedPath);
		}
		return FPackageName::IsValidObjectPath(CanonicalPath);
	}

	void WriteDiagnostics(const FBlueprintCompileResult& Compilation, int32 MessageLimit, FJsonObject& Result)
	{
		Result.SetBoolField(TEXT("compiled"), Compilation.bSuccess);
		Result.SetStringField(TEXT("compile_status"), Compilation.StatusString);
		Result.SetNumberField(TEXT("error_count"), Compilation.ErrorCount);
		Result.SetNumberField(TEXT("warning_count"), Compilation.WarningCount);
		Result.SetNumberField(TEXT("diagnostic_count"), Compilation.Messages.Num());
		Result.SetBoolField(TEXT("diagnostics_truncated"), Compilation.Messages.Num() > MessageLimit);

		TArray<TSharedPtr<FJsonValue>> Diagnostics;
		Diagnostics.Reserve(FMath::Min(Compilation.Messages.Num(), MessageLimit));
		for (const TCHAR* Severity : {TEXT("Error"), TEXT("Warning"), TEXT("Info")})
		{
			for (const FBlueprintCompileMessage& Message : Compilation.Messages)
			{
				if (Diagnostics.Num() == MessageLimit)
				{
					break;
				}
				if (Message.Severity != Severity)
				{
					continue;
				}
				TSharedRef<FJsonObject> Diagnostic = MakeShared<FJsonObject>();
				Diagnostic->SetStringField(TEXT("severity"), Message.Severity);
				Diagnostic->SetStringField(TEXT("message"), Message.Message.Left(MaxMessageChars));
				if (Message.Message.Len() > MaxMessageChars)
				{
					Diagnostic->SetBoolField(TEXT("message_truncated"), true);
				}
				if (!Message.NodeName.IsEmpty())
				{
					Diagnostic->SetStringField(TEXT("node"), Message.NodeName.Left(MaxMessageChars));
				}
				if (Message.NodeGuid.IsValid())
				{
					Diagnostic->SetStringField(TEXT("node_guid"), Message.NodeGuid.ToString(EGuidFormats::DigitsWithHyphens));
				}
				if (!Message.GraphName.IsEmpty())
				{
					Diagnostic->SetStringField(TEXT("graph"), Message.GraphName);
				}
				if (!Message.ObjectPath.IsEmpty())
				{
					Diagnostic->SetStringField(TEXT("object_path"), Message.ObjectPath);
				}
				Diagnostics.Add(MakeShared<FJsonValueObject>(Diagnostic));
			}
		}
		Result.SetArrayField(TEXT("diagnostics"), MoveTemp(Diagnostics));
	}
}

FMCPToolInfo FMCPTool_BlueprintDiagnostics::GetInfo() const
{
	FMCPToolInfo Info;
	Info.Name = TEXT("blueprint_diagnostics");
	Info.Description = TEXT(
		"Compile an explicit batch of project Blueprints and return fresh compiler evidence for each one. "
		"Reports errors even when no node is associated with them. Does not save packages. The compiler can "
		"rebuild generated classes and reinstance objects in memory, so use outside PIE. A compile or load "
		"failure is reported per asset. Check the pass field before continuing.");
	Info.Parameters = {
		FMCPToolParameter(TEXT("asset_paths"), TEXT("array"),
			TEXT("1-16 /Game Blueprint package or object paths. Repeated paths are compiled once"), true),
		FMCPToolParameter(TEXT("max_messages_per_asset"), TEXT("number"),
			TEXT("Return at most this many diagnostics per Blueprint (integer 1-40, default 15), with errors first"),
			false, TEXT("15"))
	};
	Info.Annotations = FMCPToolAnnotations::Modifying();
	return Info;
}

FMCPToolResult FMCPTool_BlueprintDiagnostics::Execute(const TSharedRef<FJsonObject>& Params)
{
	const TArray<TSharedPtr<FJsonValue>>* InputPaths = nullptr;
	if (!Params->TryGetArrayField(TEXT("asset_paths"), InputPaths) ||
		!InputPaths || InputPaths->IsEmpty() || InputPaths->Num() > MaxAssets)
	{
		return FMCPToolResult::Error(TEXT("asset_paths must be an array of 1-16 Blueprint paths"));
	}

	double NumericLimit = DefaultMessageLimit;
	const TSharedPtr<FJsonValue> RequestedLimit = Params->TryGetField(TEXT("max_messages_per_asset"));
	if (RequestedLimit && (RequestedLimit->Type != EJson::Number || !RequestedLimit->TryGetNumber(NumericLimit) ||
			!FMath::IsFinite(NumericLimit) || NumericLimit < 1 || NumericLimit > MaxMessageLimit ||
			FMath::FloorToDouble(NumericLimit) != NumericLimit))
	{
		return FMCPToolResult::Error(TEXT("max_messages_per_asset must be an integer from 1 to 40"));
	}
	const int32 MessageLimit = static_cast<int32>(NumericLimit);

	// Reject invalid request syntax before compiling any asset.
	TArray<FString> Paths;
	TSet<FName> Seen;
	Paths.Reserve(InputPaths->Num());
	for (int32 Index = 0; Index < InputPaths->Num(); ++Index)
	{
		FString Path;
		FString CanonicalPath;
		const TSharedPtr<FJsonValue>& Input = (*InputPaths)[Index];
		if (!Input || Input->Type != EJson::String || !Input->TryGetString(Path) || !NormalizePath(Path, CanonicalPath))
		{
			return FMCPToolResult::Error(FString::Printf(
				TEXT("asset_paths[%d] must be a valid Blueprint package or object path under /Game"), Index));
		}
		const FName PathKey(*CanonicalPath);
		if (!Seen.Contains(PathKey))
		{
			Seen.Add(PathKey);
			Paths.Add(MoveTemp(CanonicalPath));
		}
	}

	if (!GEditor || GEditor->IsPlaySessionInProgress())
	{
		return FMCPToolResult::Error(TEXT("Blueprint diagnostics requires an editor outside Play In Editor"));
	}

	int32 Passed = 0;
	int32 Failed = 0;
	int32 Unavailable = 0;
	TArray<TSharedPtr<FJsonValue>> Results;
	Results.Reserve(Paths.Num());
	for (const FString& Path : Paths)
	{
		TSharedRef<FJsonObject> Result = MakeShared<FJsonObject>();
		Result->SetStringField(TEXT("asset_path"), Path);
		Results.Add(MakeShared<FJsonValueObject>(Result));

		UBlueprint* Blueprint = LoadObject<UBlueprint>(nullptr, *Path, nullptr, LOAD_NoWarn | LOAD_Quiet);
		FString Error;
		if (!Blueprint)
		{
			Error = TEXT("No Blueprint could be loaded at this path");
		}
		else if (!Blueprint->GetPathName().Equals(Path, ESearchCase::IgnoreCase))
		{
			Error = FString::Printf(TEXT("This path redirects to '%s'. Request that Blueprint directly"),
				*Blueprint->GetPathName());
		}
		else
		{
			FBlueprintLoader::IsBlueprintEditable(Blueprint, Error);
		}
		if (!Error.IsEmpty())
		{
			++Unavailable;
			Result->SetStringField(TEXT("outcome"), TEXT("unavailable"));
			Result->SetStringField(TEXT("reason"), Error);
			continue;
		}

		Result->SetStringField(TEXT("asset_path"), Blueprint->GetPathName());
		const FBlueprintCompileResult Compilation = FBlueprintLoader::CompileBlueprintWithResult(Blueprint, /*bSkipSave=*/true);
		WriteDiagnostics(Compilation, MessageLimit, *Result);
		if (Compilation.bSuccess)
		{
			++Passed;
			Result->SetStringField(TEXT("outcome"), TEXT("passed"));
		}
		else
		{
			++Failed;
			Result->SetStringField(TEXT("outcome"), TEXT("compile_failed"));
		}
	}

	TSharedRef<FJsonObject> Data = MakeShared<FJsonObject>();
	Data->SetBoolField(TEXT("pass"), Failed == 0 && Unavailable == 0);
	Data->SetNumberField(TEXT("checked"), Paths.Num());
	Data->SetNumberField(TEXT("duplicates_skipped"), InputPaths->Num() - Paths.Num());
	Data->SetNumberField(TEXT("passed"), Passed);
	Data->SetNumberField(TEXT("failed"), Failed);
	Data->SetNumberField(TEXT("unavailable"), Unavailable);
	Data->SetArrayField(TEXT("assets"), MoveTemp(Results));
	return FMCPToolResult::Success(FString::Printf(TEXT("Blueprint diagnostics: %d passed, %d failed, %d unavailable"),
		Passed, Failed, Unavailable), Data);
}
