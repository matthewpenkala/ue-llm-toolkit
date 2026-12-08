// Copyright Natali Caggiano. All Rights Reserved.

#include "PropertyPathParser.h"

bool FPropertyPathParser::ParseSegment(const FString& Raw, FString& OutName, int32& OutIndex, FString& OutErr)
{
	OutIndex = INDEX_NONE;
	OutName.Empty();
	OutErr.Empty();

	if (Raw.IsEmpty())
	{
		OutErr = TEXT("Empty path segment");
		return false;
	}

	const int32 Open = Raw.Find(TEXT("["));
	if (Open == INDEX_NONE)
	{
		if (Raw.Contains(TEXT("]")))
		{
			OutErr = FString::Printf(TEXT("Malformed path segment '%s' (expected Name[N])"), *Raw);
			return false;
		}
		OutName = Raw;
		return true;
	}

	if (Open == 0)
	{
		OutErr = FString::Printf(TEXT("Malformed path segment '%s' (expected Name[N])"), *Raw);
		return false;
	}

	const int32 Close = Raw.Find(TEXT("]"));
	if (Close == INDEX_NONE || Close != Raw.Len() - 1 || Close <= Open + 1)
	{
		OutErr = FString::Printf(TEXT("Malformed path segment '%s' (expected Name[N])"), *Raw);
		return false;
	}

	const FStringView IndexText = FStringView(Raw).Mid(Open + 1, Close - Open - 1);
	if (!ParseIndex(IndexText, OutIndex))
	{
		OutErr = FString::Printf(TEXT("Invalid array index in '%s' (expected up to nine decimal digits)"), *Raw);
		return false;
	}

	OutName = Raw.Left(Open);
	return true;
}

bool FPropertyPathParser::ParseIndex(FStringView Text, int32& OutIndex)
{
	if (Text.IsEmpty() || Text.Len() > 9)
	{
		return false;
	}

	int32 Index = 0;
	for (TCHAR Character : Text)
	{
		if (Character < TEXT('0') || Character > TEXT('9'))
		{
			return false;
		}
		Index = Index * 10 + (Character - TEXT('0'));
	}
	OutIndex = Index;
	return true;
}

bool FPropertyPathParser::SplitPath(const FString& Path, TArray<FString>& OutSegments, FString& OutErr)
{
	OutSegments.Reset();
	OutErr.Empty();

	if (Path.IsEmpty())
	{
		OutErr = TEXT("Empty property path");
		return false;
	}

	if (Path.StartsWith(TEXT(".")) || Path.EndsWith(TEXT(".")))
	{
		OutErr = TEXT("Property path cannot start or end with a dot");
		return false;
	}

	if (Path.Contains(TEXT("..")))
	{
		OutErr = TEXT("Property path cannot contain consecutive dots");
		return false;
	}

	Path.ParseIntoArray(OutSegments, TEXT("."), true);

	if (OutSegments.Num() == 0)
	{
		OutErr = TEXT("Empty property path");
		return false;
	}

	return true;
}
