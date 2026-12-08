#pragma once

#include "MCP/MCPToolBase.h"

/** Inspect saved package metadata without loading assets or running validators. */
class FMCPTool_AssetAudit : public FMCPToolBase
{
public:
	virtual FMCPToolInfo GetInfo() const override;
	virtual FMCPToolResult Execute(const TSharedRef<FJsonObject>& Params) override;
};
