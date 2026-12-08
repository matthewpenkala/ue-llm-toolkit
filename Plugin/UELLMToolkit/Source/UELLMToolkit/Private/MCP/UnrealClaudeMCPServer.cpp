// Copyright Natali Caggiano. All Rights Reserved.

#include "UnrealClaudeMCPServer.h"
#include "MCPToolRegistry.h"
#include "UnrealClaudeModule.h"
#include "UnrealClaudeConstants.h"
#include "HttpServerModule.h"
#include "IHttpRouter.h"
#include "HttpServerRequest.h"
#include "HttpServerResponse.h"
#include "IPAddress.h"
#include "Interfaces/IPluginManager.h"
#include "Dom/JsonObject.h"
#include "HAL/PlatformProcess.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonWriter.h"

namespace
{
	bool MatchesEditorProcess(const FHttpServerRequest& Request)
	{
		const TArray<FString>* ExpectedPid = Request.Headers.Find(TEXT("x-ue-editor-pid"));
		return !ExpectedPid || (ExpectedPid->Num() == 1 &&
			(*ExpectedPid)[0] == LexToString(FPlatformProcess::GetCurrentProcessId()));
	}
}

FUnrealClaudeMCPServer::FUnrealClaudeMCPServer()
	: bIsRunning(false)
	, ServerPort(UnrealClaudeConstants::MCPServer::DefaultPort)
{
	ToolRegistry = MakeShared<FMCPToolRegistry>();
}

FUnrealClaudeMCPServer::~FUnrealClaudeMCPServer()
{
	Stop();
}

bool FUnrealClaudeMCPServer::Start(uint32 Port)
{
	if (bIsRunning)
	{
		UE_LOG(LogUnrealClaude, Warning, TEXT("MCP Server is already running on port %d"), ServerPort);
		return true;
	}

	ServerPort = Port;

	FHttpServerModule& HttpServerModule = FHttpServerModule::Get();
	// Bind failures can only be reported after the module enables its listeners.
	HttpServerModule.StartAllListeners();
	HttpRouter = HttpServerModule.GetHttpRouter(ServerPort, /*bFailOnBindFailure=*/true);
	if (!HttpRouter.IsValid())
	{
		UE_LOG(LogUnrealClaude, Error, TEXT("Failed to get HTTP router for port %d"), ServerPort);
		return false;
	}

	if (!SetupRoutes())
	{
		UE_LOG(LogUnrealClaude, Error, TEXT("Could not register toolkit routes on port %u"), ServerPort);
		UnbindRoutes();
		return false;
	}

	bIsRunning = true;

	// Start the async task queue
	if (ToolRegistry.IsValid())
	{
		ToolRegistry->StartTaskQueue();
	}

	UE_LOG(LogUnrealClaude, Log, TEXT("MCP Server started on http://localhost:%d"), ServerPort);
	UE_LOG(LogUnrealClaude, Log, TEXT("  GET  /mcp/tools      - List available tools"));
	UE_LOG(LogUnrealClaude, Log, TEXT("  POST /mcp/tool/{name} - Execute a tool"));
	UE_LOG(LogUnrealClaude, Log, TEXT("  GET  /mcp/status     - Server status"));

	return true;
}

void FUnrealClaudeMCPServer::Stop()
{
	if (!bIsRunning)
	{
		return;
	}

	// Stop the async task queue first
	if (ToolRegistry.IsValid())
	{
		ToolRegistry->StopTaskQueue();
	}

	UnbindRoutes();
	bIsRunning = false;
	UE_LOG(LogUnrealClaude, Log, TEXT("MCP Server stopped"));
}

void FUnrealClaudeMCPServer::UnbindRoutes()
{
	for (FHttpRouteHandle* Handle : { &ListToolsHandle, &ExecuteToolHandle, &StatusHandle })
	{
		if (Handle->IsValid())
		{
			HttpRouter->UnbindRoute(*Handle);
			Handle->Reset();
		}
	}
	HttpRouter.Reset();
}

bool FUnrealClaudeMCPServer::SetupRoutes()
{
	// GET /mcp/tools - List all available tools
	ListToolsHandle = HttpRouter->BindRoute(
		FHttpPath(TEXT("/mcp/tools")),
		EHttpServerRequestVerbs::VERB_GET,
		FHttpRequestHandler::CreateRaw(this, &FUnrealClaudeMCPServer::HandleListTools)
	);

	// POST /mcp/tool/* - Execute a tool (wildcard path)
	ExecuteToolHandle = HttpRouter->BindRoute(
		FHttpPath(TEXT("/mcp/tool")),
		EHttpServerRequestVerbs::VERB_POST,
		FHttpRequestHandler::CreateRaw(this, &FUnrealClaudeMCPServer::HandleExecuteTool)
	);

	// GET /mcp/status - Server status
	StatusHandle = HttpRouter->BindRoute(
		FHttpPath(TEXT("/mcp/status")),
		EHttpServerRequestVerbs::VERB_GET,
		FHttpRequestHandler::CreateRaw(this, &FUnrealClaudeMCPServer::HandleStatus)
	);
	return ListToolsHandle.IsValid() && ExecuteToolHandle.IsValid() && StatusHandle.IsValid();
}

bool FUnrealClaudeMCPServer::IsLocalRequest(const FHttpServerRequest& Request) const
{
	if (!Request.PeerAddress.IsValid() || Request.Headers.Contains(TEXT("origin"))
		|| Request.Headers.Contains(TEXT("sec-fetch-site")))
	{
		return false;
	}

	const TArray<uint8> Address = Request.PeerAddress->GetRawIp();
	static const TArray<uint8> IPv6Loopback = { 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1 };
	static const TArray<uint8> MappedLoopback = { 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 255, 255, 127, 0, 0, 1 };
	if (!(Address.Num() == 4 && Address[0] == 127) && Address != IPv6Loopback && Address != MappedLoopback)
	{
		return false;
	}

	const TArray<FString>* Hosts = Request.Headers.Find(TEXT("host"));
	if (!Hosts || Hosts->Num() != 1)
	{
		return false;
	}

	const FString Authority = (*Hosts)[0].TrimStartAndEnd();
	const FString PortSuffix = FString::Printf(TEXT(":%u"), ServerPort);
	for (const TCHAR* Host : { TEXT("localhost"), TEXT("127.0.0.1"), TEXT("[::1]") })
	{
		if (Authority == Host || Authority == FString(Host) + PortSuffix)
		{
			return true;
		}
	}
	return false;
}

bool FUnrealClaudeMCPServer::HandleListTools(const FHttpServerRequest& Request, const FHttpResultCallback& OnComplete)
{
	if (!IsLocalRequest(Request))
	{
		OnComplete(CreateErrorResponse(TEXT("The toolkit accepts native clients on loopback only"), EHttpServerResponseCodes::Forbidden));
		return true;
	}
	if (!MatchesEditorProcess(Request))
	{
		OnComplete(CreateErrorResponse(TEXT("The requested editor process has changed"), EHttpServerResponseCodes::Conflict));
		return true;
	}

	TSharedPtr<FJsonObject> ResponseJson = MakeShared<FJsonObject>();

	TArray<TSharedPtr<FJsonValue>> ToolsArray;

	if (ToolRegistry.IsValid())
	{
		TArray<FMCPToolInfo> Tools = ToolRegistry->GetAllTools();
		for (const FMCPToolInfo& Tool : Tools)
		{
			TSharedPtr<FJsonObject> ToolJson = MakeShared<FJsonObject>();
			ToolJson->SetStringField(TEXT("name"), Tool.Name);
			ToolJson->SetStringField(TEXT("description"), Tool.Description);

			// Add parameters schema
			TArray<TSharedPtr<FJsonValue>> ParamsArray;
			for (const FMCPToolParameter& Param : Tool.Parameters)
			{
				TSharedPtr<FJsonObject> ParamJson = MakeShared<FJsonObject>();
				ParamJson->SetStringField(TEXT("name"), Param.Name);
				ParamJson->SetStringField(TEXT("type"), Param.Type);
				ParamJson->SetStringField(TEXT("description"), Param.Description);
				ParamJson->SetBoolField(TEXT("required"), Param.bRequired);
				if (!Param.DefaultValue.IsEmpty())
				{
					ParamJson->SetStringField(TEXT("default"), Param.DefaultValue);
				}
				ParamsArray.Add(MakeShared<FJsonValueObject>(ParamJson));
			}
			ToolJson->SetArrayField(TEXT("parameters"), ParamsArray);

			// Add tool annotations (behavioral hints for LLM clients)
			TSharedPtr<FJsonObject> AnnotationsJson = MakeShared<FJsonObject>();
			AnnotationsJson->SetBoolField(TEXT("readOnlyHint"), Tool.Annotations.bReadOnlyHint);
			AnnotationsJson->SetBoolField(TEXT("destructiveHint"), Tool.Annotations.bDestructiveHint);
			AnnotationsJson->SetBoolField(TEXT("idempotentHint"), Tool.Annotations.bIdempotentHint);
			AnnotationsJson->SetBoolField(TEXT("openWorldHint"), Tool.Annotations.bOpenWorldHint);
			ToolJson->SetObjectField(TEXT("annotations"), AnnotationsJson);

			ToolsArray.Add(MakeShared<FJsonValueObject>(ToolJson));
		}
	}

	ResponseJson->SetArrayField(TEXT("tools"), ToolsArray);

	FString JsonString;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&JsonString);
	FJsonSerializer::Serialize(ResponseJson.ToSharedRef(), Writer);

	OnComplete(CreateJsonResponse(JsonString));
	return true;
}

bool FUnrealClaudeMCPServer::HandleExecuteTool(const FHttpServerRequest& Request, const FHttpResultCallback& OnComplete)
{
	if (!IsLocalRequest(Request))
	{
		OnComplete(CreateErrorResponse(TEXT("The toolkit accepts native clients on loopback only"), EHttpServerResponseCodes::Forbidden));
		return true;
	}

	if (!MatchesEditorProcess(Request))
	{
		OnComplete(CreateErrorResponse(TEXT("The requested editor process has changed"), EHttpServerResponseCodes::Conflict));
		return true;
	}

	// Extract tool name from path: /mcp/tool/{name}
	FString RelativePath = Request.RelativePath.GetPath();

	// Parse tool name from path
	FString ToolName;
	if (RelativePath.StartsWith(TEXT("/mcp/tool/")))
	{
		ToolName = RelativePath.RightChop(10); // Remove "/mcp/tool/"
	}
	else if (RelativePath.StartsWith(TEXT("/")))
	{
		ToolName = RelativePath.RightChop(1);
	}
	else
	{
		ToolName = RelativePath;
	}

	if (ToolName.IsEmpty())
	{
		OnComplete(CreateErrorResponse(TEXT("Tool name not specified. Use POST /mcp/tool/{toolname}"), EHttpServerResponseCodes::BadRequest));
		return true;
	}

	// Parse JSON body for parameters
	TSharedPtr<FJsonObject> ParamsJson;
	if (Request.Body.Num() > UnrealClaudeConstants::MCPServer::MaxRequestBodySize)
	{
		UE_LOG(LogUnrealClaude, Warning, TEXT("Request body too large: %d bytes (max %d)"), Request.Body.Num(), UnrealClaudeConstants::MCPServer::MaxRequestBodySize);
		OnComplete(CreateErrorResponse(TEXT("Request body too large"), EHttpServerResponseCodes::RequestTooLarge));
		return true;
	}
	if (Request.Body.Num() > 0)
	{
		const TArray<FString>* ContentTypes = Request.Headers.Find(TEXT("content-type"));
		const FString ContentType = ContentTypes && ContentTypes->Num() == 1 ? (*ContentTypes)[0] : FString();
		FString MediaType;
		if (!ContentType.Split(TEXT(";"), &MediaType, nullptr))
		{
			MediaType = ContentType;
		}
		if (!MediaType.TrimStartAndEnd().Equals(TEXT("application/json"), ESearchCase::IgnoreCase))
		{
			OnComplete(CreateErrorResponse(TEXT("Send a JSON body with Content-Type: application/json"), EHttpServerResponseCodes::UnsupportedMedia));
			return true;
		}

		const FUTF8ToTCHAR Characters(reinterpret_cast<const ANSICHAR*>(Request.Body.GetData()), Request.Body.Num());
		const FString BodyString(Characters.Length(), Characters.Get());
		TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(BodyString);
		if (!FJsonSerializer::Deserialize(Reader, ParamsJson) || !ParamsJson.IsValid())
		{
			UE_LOG(LogUnrealClaude, Warning, TEXT("Rejected invalid JSON request body"));
			OnComplete(CreateErrorResponse(TEXT("Invalid JSON body"), EHttpServerResponseCodes::BadRequest));
			return true;
		}
	}
	else
	{
		ParamsJson = MakeShared<FJsonObject>();
	}

	// Execute tool
	if (!ToolRegistry.IsValid())
	{
		OnComplete(CreateErrorResponse(TEXT("Tool registry not initialized"), EHttpServerResponseCodes::ServerError));
		return true;
	}

	const FMCPToolResult Result = ToolRegistry->ExecuteTool(ToolName, ParamsJson.ToSharedRef());

	// Build response
	TSharedPtr<FJsonObject> ResponseJson = MakeShared<FJsonObject>();
	ResponseJson->SetBoolField(TEXT("success"), Result.bSuccess);
	ResponseJson->SetStringField(TEXT("message"), Result.Message);

	if (Result.Data.IsValid())
	{
		ResponseJson->SetObjectField(TEXT("data"), Result.Data);
	}

	FString JsonString;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&JsonString);
	FJsonSerializer::Serialize(ResponseJson.ToSharedRef(), Writer);

	EHttpServerResponseCodes Code = Result.bSuccess ? EHttpServerResponseCodes::Ok : EHttpServerResponseCodes::BadRequest;
	OnComplete(CreateJsonResponse(JsonString, Code));
	return true;
}

bool FUnrealClaudeMCPServer::HandleStatus(const FHttpServerRequest& Request, const FHttpResultCallback& OnComplete)
{
	if (!IsLocalRequest(Request))
	{
		OnComplete(CreateErrorResponse(TEXT("The toolkit accepts native clients on loopback only"), EHttpServerResponseCodes::Forbidden));
		return true;
	}

	TSharedPtr<FJsonObject> ResponseJson = MakeShared<FJsonObject>();

	ResponseJson->SetStringField(TEXT("status"), TEXT("running"));
	ResponseJson->SetNumberField(TEXT("port"), ServerPort);
	ResponseJson->SetNumberField(TEXT("processId"), FPlatformProcess::GetCurrentProcessId());
	if (const TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("UELLMToolkit")))
	{
		ResponseJson->SetStringField(TEXT("version"), Plugin->GetDescriptor().VersionName);
	}
	ResponseJson->SetNumberField(TEXT("toolCount"), ToolRegistry.IsValid() ? ToolRegistry->GetAllTools().Num() : 0);

	// Add list of available tools
	if (ToolRegistry.IsValid())
	{
		TArray<TSharedPtr<FJsonValue>> ToolsArray;
		for (const FMCPToolInfo& ToolInfo : ToolRegistry->GetAllTools())
		{
			TSharedPtr<FJsonObject> ToolObj = MakeShared<FJsonObject>();
			ToolObj->SetStringField(TEXT("name"), ToolInfo.Name);
			ToolObj->SetStringField(TEXT("description"), ToolInfo.Description);
			ToolsArray.Add(MakeShared<FJsonValueObject>(ToolObj));
		}
		ResponseJson->SetArrayField(TEXT("tools"), ToolsArray);
	}

	// Add project info
	ResponseJson->SetStringField(TEXT("projectName"), FApp::GetProjectName());
	ResponseJson->SetStringField(TEXT("projectDirectory"), FPaths::ConvertRelativePathToFull(FPaths::ProjectDir()));
	if (!FPaths::GetProjectFilePath().IsEmpty())
	{
		ResponseJson->SetStringField(TEXT("projectFile"), FPaths::ConvertRelativePathToFull(FPaths::GetProjectFilePath()));
	}
	TSharedRef<FJsonObject> Capabilities = MakeShared<FJsonObject>();
	Capabilities->SetBoolField(TEXT("editorPidBinding"), true);
	ResponseJson->SetObjectField(TEXT("capabilities"), Capabilities);
	ResponseJson->SetStringField(TEXT("engineVersion"), FEngineVersion::Current().ToString());

	FString JsonString;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&JsonString);
	FJsonSerializer::Serialize(ResponseJson.ToSharedRef(), Writer);

	OnComplete(CreateJsonResponse(JsonString));
	return true;
}

TUniquePtr<FHttpServerResponse> FUnrealClaudeMCPServer::CreateJsonResponse(const FString& JsonContent, EHttpServerResponseCodes Code)
{
	TUniquePtr<FHttpServerResponse> Response = FHttpServerResponse::Create(JsonContent, TEXT("application/json"));
	Response->Code = Code;

	Response->Headers.Add(TEXT("Cache-Control"), { TEXT("no-store") });
	Response->Headers.Add(TEXT("X-Content-Type-Options"), { TEXT("nosniff") });

	return Response;
}

TUniquePtr<FHttpServerResponse> FUnrealClaudeMCPServer::CreateErrorResponse(const FString& Message, EHttpServerResponseCodes Code)
{
	TSharedPtr<FJsonObject> ErrorJson = MakeShared<FJsonObject>();
	ErrorJson->SetBoolField(TEXT("success"), false);
	ErrorJson->SetStringField(TEXT("error"), Message);

	FString JsonString;
	TSharedRef<TJsonWriter<>> Writer = TJsonWriterFactory<>::Create(&JsonString);
	FJsonSerializer::Serialize(ErrorJson.ToSharedRef(), Writer);

	return CreateJsonResponse(JsonString, Code);
}
