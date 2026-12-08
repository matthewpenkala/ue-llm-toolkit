// Copyright Natali Caggiano. All Rights Reserved.

#pragma once

#include "MCP/MCPToolBase.h"

/** Trace a bounded shortest path through saved package references. */
class FMCPTool_AssetReferencePath : public FMCPToolBase
{
public:
	virtual FMCPToolInfo GetInfo() const override;
	virtual FMCPToolResult Execute(const TSharedRef<FJsonObject>& Params) override;
};
