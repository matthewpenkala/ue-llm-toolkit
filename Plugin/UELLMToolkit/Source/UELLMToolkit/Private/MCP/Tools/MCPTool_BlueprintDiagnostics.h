#pragma once

#include "MCP/MCPToolBase.h"

class FMCPTool_BlueprintDiagnostics : public FMCPToolBase
{
public:
	virtual FMCPToolInfo GetInfo() const override;
	virtual FMCPToolResult Execute(const TSharedRef<FJsonObject>& Params) override;
};
