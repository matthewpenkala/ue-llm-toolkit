// Copyright Natali Caggiano. All Rights Reserved.

#include "BlueprintLoader.h"
#include "MCP/MCPParamValidator.h"
#include "UnrealClaudeModule.h"
#include "Engine/BlueprintGeneratedClass.h"
#include "Kismet2/KismetEditorUtilities.h"
#include "Kismet2/BlueprintEditorUtils.h"
#include "Kismet2/CompilerResultsLog.h"
#include "AssetToolsModule.h"
#include "Factories/BlueprintFactory.h"
#include "Misc/UObjectToken.h"
#include "EdGraph/EdGraph.h"
#include "EdGraph/EdGraphNode.h"

UBlueprint* FBlueprintLoader::LoadBlueprint(const FString& BlueprintPath, FString& OutError)
{
	if (BlueprintPath.IsEmpty())
	{
		OutError = TEXT("Blueprint path cannot be empty");
		return nullptr;
	}

	// Try to load the Blueprint directly
	UBlueprint* Blueprint = LoadObject<UBlueprint>(nullptr, *BlueprintPath);

	// If not found, try with /Game/ prefix
	if (!Blueprint)
	{
		FString AdjustedPath = BlueprintPath;
		if (!AdjustedPath.StartsWith(TEXT("/")))
		{
			AdjustedPath = TEXT("/Game/") + AdjustedPath;
		}
		Blueprint = LoadObject<UBlueprint>(nullptr, *AdjustedPath);
	}

	if (!Blueprint)
	{
		OutError = FString::Printf(TEXT("Could not load Blueprint: %s"), *BlueprintPath);
		return nullptr;
	}

	return Blueprint;
}

bool FBlueprintLoader::ValidateBlueprintPath(const FString& BlueprintPath, FString& OutError)
{
	// Delegate to MCPParamValidator for comprehensive security validation
	return FMCPParamValidator::ValidateBlueprintPath(BlueprintPath, OutError);
}

bool FBlueprintLoader::IsBlueprintEditable(UBlueprint* Blueprint, FString& OutError)
{
	if (!Blueprint)
	{
		OutError = TEXT("Blueprint is null");
		return false;
	}

	UPackage* Package = Blueprint->GetPackage();
	if (!Package)
	{
		OutError = TEXT("Blueprint package is invalid");
		return false;
	}

	// Block engine Blueprints
	FString PackageName = Package->GetName();
	if (PackageName.StartsWith(TEXT("/Engine/")) || PackageName.StartsWith(TEXT("/Script/")))
	{
		OutError = TEXT("Cannot modify engine Blueprints");
		return false;
	}

	// Block cooked packages
	if (Package->HasAnyPackageFlags(PKG_Cooked))
	{
		OutError = TEXT("Blueprint package is read-only (cooked)");
		return false;
	}

	return true;
}

bool FBlueprintLoader::CompileBlueprint(UBlueprint* Blueprint, FString& OutError)
{
	// Use the detailed version and extract simple result
	FBlueprintCompileResult Result = CompileBlueprintWithResult(Blueprint);
	if (!Result.bSuccess)
	{
		// Return the verbose output for backward compatibility
		OutError = Result.VerboseOutput.IsEmpty() ?
			TEXT("Blueprint compilation failed") : Result.VerboseOutput;
		return false;
	}
	return true;
}

namespace
{
	FBlueprintCompileMessage ReadCompileMessage(const FTokenizedMessage& Line)
	{
		FBlueprintCompileMessage Message;
		const EMessageSeverity::Type Severity = Line.GetSeverity();
		Message.Severity = Severity <= EMessageSeverity::Error ? TEXT("Error")
			: Severity <= EMessageSeverity::Warning ? TEXT("Warning") : TEXT("Info");
		Message.Message = Line.ToText().ToString();

		for (const TSharedRef<IMessageToken>& Token : Line.GetMessageTokens())
		{
			const UObject* Source = nullptr;
			const UEdGraphNode* Node = nullptr;
			if (Token->GetType() == EMessageToken::EdGraph)
			{
				const FEdGraphToken& GraphToken = static_cast<const FEdGraphToken&>(Token.Get());
				Source = GraphToken.GetGraphObject();
				if (const UEdGraphPin* Pin = GraphToken.GetPin())
				{
					Node = Pin->GetOwningNodeUnchecked();
				}
			}
			else if (Token->GetType() == EMessageToken::Object)
			{
				Source = static_cast<const FUObjectToken&>(Token.Get()).GetObject().Get();
			}

			if (!Node)
			{
				Node = Cast<UEdGraphNode>(Source);
			}
			if (Node)
			{
				Message.NodeName = Node->GetNodeTitle(ENodeTitleType::ListView).ToString();
				Message.NodeGuid = Node->NodeGuid;
				Message.ObjectPath = Node->GetPathName();
				if (const UEdGraph* Graph = Node->GetGraph())
				{
					Message.GraphName = Graph->GetName();
				}
				break;
			}
			if (Source && Message.ObjectPath.IsEmpty())
			{
				Message.ObjectPath = Source->GetPathName();
				if (const UEdGraph* Graph = Cast<UEdGraph>(Source))
				{
					Message.GraphName = Graph->GetName();
				}
			}
		}
		return Message;
	}
}

FBlueprintCompileResult FBlueprintLoader::CompileBlueprintWithResult(UBlueprint* Blueprint, bool bSkipSave)
{
	FBlueprintCompileResult Result;
	if (!Blueprint)
	{
		Result.StatusString = TEXT("Error");
		Result.VerboseOutput = TEXT("Blueprint is null");
		FBlueprintCompileMessage& Message = Result.Messages.AddDefaulted_GetRef();
		Message.Severity = TEXT("Error");
		Message.Message = Result.VerboseOutput;
		Result.ErrorCount = 1;
		return Result;
	}

	// Existing mutating tools rely on the structural modification notification.
	if (!bSkipSave)
	{
		FBlueprintEditorUtils::MarkBlueprintAsStructurallyModified(Blueprint);
	}

	FCompilerResultsLog CompilerLog;
	CompilerLog.bSilentMode = bSkipSave;
	CompilerLog.SetSourcePath(Blueprint->GetPathName());
	FKismetEditorUtilities::CompileBlueprint(Blueprint,
		bSkipSave ? EBlueprintCompileOptions::SkipSave : EBlueprintCompileOptions::None, &CompilerLog);

	Result.ErrorCount = CompilerLog.NumErrors;
	Result.WarningCount = CompilerLog.NumWarnings;
	switch (Blueprint->Status)
	{
	case BS_Error:
		Result.StatusString = TEXT("Error");
		break;
	case BS_UpToDate:
		Result.StatusString = TEXT("UpToDate");
		Result.bSuccess = Result.ErrorCount == 0;
		break;
	case BS_UpToDateWithWarnings:
		Result.StatusString = TEXT("UpToDateWithWarnings");
		Result.bSuccess = Result.ErrorCount == 0;
		break;
	case BS_Dirty:
		Result.StatusString = TEXT("Dirty");
		break;
	default:
		Result.StatusString = TEXT("Unknown");
		break;
	}
	Result.Messages.Reserve(CompilerLog.Messages.Num());
	for (const TSharedRef<FTokenizedMessage>& Line : CompilerLog.Messages)
	{
		Result.Messages.Add(ReadCompileMessage(*Line));
	}
	if (Blueprint->Status == BS_Error && Result.ErrorCount == 0)
	{
		FBlueprintCompileMessage& Message = Result.Messages.AddDefaulted_GetRef();
		Message.Severity = TEXT("Error");
		Message.Message = TEXT("Blueprint compilation failed without a compiler diagnostic");
		Result.ErrorCount = 1;
	}

	TStringBuilder<1024> VerboseBuilder;
	VerboseBuilder.Appendf(TEXT("Compiling Blueprint: %s\nStatus: %s\n\n--- Compiler Messages ---\n"),
		*Blueprint->GetName(), *Result.StatusString);
	for (const FBlueprintCompileMessage& Message : Result.Messages)
	{
		VerboseBuilder.Appendf(TEXT("[%s] %s\n"), *Message.Severity, *Message.Message);
	}
	VerboseBuilder.Appendf(TEXT("\n--- Summary ---\nErrors: %d\nWarnings: %d\nResult: %s\n"),
		Result.ErrorCount, Result.WarningCount, Result.bSuccess ? TEXT("Success") : TEXT("Failed"));
	Result.VerboseOutput = VerboseBuilder.ToString();

	UE_LOG(LogUnrealClaude, Log, TEXT("Blueprint '%s' compiled: %s (Errors: %d, Warnings: %d)"),
		*Blueprint->GetName(), *Result.StatusString, Result.ErrorCount, Result.WarningCount);
	return Result;
}


void FBlueprintLoader::MarkBlueprintDirty(UBlueprint* Blueprint)
{
	if (Blueprint)
	{
		Blueprint->MarkPackageDirty();
	}
}

UBlueprint* FBlueprintLoader::CreateBlueprint(
	const FString& PackagePath,
	const FString& BlueprintName,
	UClass* ParentClass,
	EBlueprintType BlueprintType,
	FString& OutError)
{
	if (PackagePath.IsEmpty() || BlueprintName.IsEmpty())
	{
		OutError = TEXT("Package path and Blueprint name are required");
		return nullptr;
	}

	if (!ParentClass)
	{
		OutError = TEXT("Parent class is required");
		return nullptr;
	}

	// Create the package path
	FString FullPath = PackagePath / BlueprintName;
	UPackage* Package = CreatePackage(*FullPath);
	if (!Package)
	{
		OutError = FString::Printf(TEXT("Failed to create package: %s"), *FullPath);
		return nullptr;
	}

	// Create Blueprint factory
	UBlueprintFactory* Factory = NewObject<UBlueprintFactory>();
	Factory->ParentClass = ParentClass;
	Factory->BlueprintType = BlueprintType;

	// Create the Blueprint
	UBlueprint* NewBlueprint = Cast<UBlueprint>(Factory->FactoryCreateNew(
		UBlueprint::StaticClass(),
		Package,
		FName(*BlueprintName),
		RF_Public | RF_Standalone,
		nullptr,
		GWarn
	));

	if (!NewBlueprint)
	{
		OutError = TEXT("Failed to create Blueprint");
		return nullptr;
	}

	// Mark package dirty
	Package->MarkPackageDirty();

	UE_LOG(LogUnrealClaude, Log, TEXT("Created Blueprint: %s (Parent: %s)"),
		*FullPath, *ParentClass->GetName());

	return NewBlueprint;
}

UClass* FBlueprintLoader::FindParentClass(const FString& ParentClassName, FString& OutError)
{
	if (ParentClassName.IsEmpty())
	{
		OutError = TEXT("Parent class name cannot be empty");
		return nullptr;
	}

	UClass* ParentClass = nullptr;

	// Try full path first
	ParentClass = LoadClass<UObject>(nullptr, *ParentClassName);

	// Try common engine prefixes
	if (!ParentClass)
	{
		ParentClass = LoadClass<UObject>(nullptr,
			*FString::Printf(TEXT("/Script/Engine.%s"), *ParentClassName));
	}

	if (!ParentClass)
	{
		ParentClass = LoadClass<UObject>(nullptr,
			*FString::Printf(TEXT("/Script/CoreUObject.%s"), *ParentClassName));
	}

	// Try finding by short name
	if (!ParentClass)
	{
		ParentClass = FindObject<UClass>(nullptr, *ParentClassName);
	}

	if (!ParentClass)
	{
		OutError = FString::Printf(TEXT("Parent class not found: %s"), *ParentClassName);
		return nullptr;
	}

	return ParentClass;
}
