# Windows built-in OCR (Windows.Media.Ocr) over a list of image files, for treatment_metrics.py.
# Local and offline: the images never leave the machine.
# MUST run under Windows PowerShell 5.1 (powershell.exe). PowerShell 7 (pwsh) cannot
# load WinRT types ("Unable to find type [Windows.Media.Ocr.OcrEngine ...]").
# Usage: powershell.exe -NoProfile -ExecutionPolicy Bypass -File winocr.ps1 -ListFile paths.txt -OutFile out.jsonl [-Lang en-US]
param(
    [Parameter(Mandatory = $true)][string]$ListFile,
    [Parameter(Mandatory = $true)][string]$OutFile,
    [string]$Lang = ""
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]

# IAsyncOperation<T> -> Task<T> bridge (WindowsRuntimeSystemExtensions.AsTask<TResult>)
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) {
    $task = $asTaskGeneric.MakeGenericMethod($t).Invoke($null, @($op))
    [void]$task.Wait(-1)
    $task.Result
}

if ($Lang) {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($Lang))
} else {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
}
if ($null -eq $engine) { throw "No OCR engine (no OCR language pack installed?)" }

$out = [System.IO.StreamWriter]::new($OutFile, $false, [System.Text.UTF8Encoding]::new($false))
try {
$total = [Diagnostics.Stopwatch]::StartNew()
foreach ($p in [System.IO.File]::ReadAllLines([System.IO.Path]::GetFullPath($ListFile))) {
    if (-not $p) { continue }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $full = [System.IO.Path]::GetFullPath($p)          # StorageFile needs an absolute backslash path
    $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($full)) ([Windows.Storage.StorageFile])
    $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $dec = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bmp = Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $tDecode = $sw.Elapsed.TotalMilliseconds
        $res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
    } finally { $stream.Dispose() }
    $words = @()
    foreach ($line in $res.Lines) {
        foreach ($w in $line.Words) {
            $r = $w.BoundingRect
            $words += [ordered]@{ text = $w.Text; x = [math]::Round($r.X, 1); y = [math]::Round($r.Y, 1); w = [math]::Round($r.Width, 1); h = [math]::Round($r.Height, 1) }
        }
    }
    $rec = [ordered]@{
        path = $p; text = $res.Text; lines = @($res.Lines | ForEach-Object { $_.Text }); words = $words
        angle = $res.TextAngle; decode_ms = [math]::Round($tDecode, 2); total_ms = [math]::Round($sw.Elapsed.TotalMilliseconds, 2)
    }
    $out.WriteLine(($rec | ConvertTo-Json -Compress -Depth 5))
}
} finally { $out.Close() }
Write-Output ("engine={0} files_ms={1:N0}" -f $engine.RecognizerLanguage.LanguageTag, $total.Elapsed.TotalMilliseconds)
