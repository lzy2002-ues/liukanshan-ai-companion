"""Synthesize WAV speech using the Mandarin voices installed in Windows."""

import json
import os
import subprocess
from pathlib import Path


_SYNTHESIZE = r"""
$ErrorActionPreference = 'Stop'
$reader = [IO.StreamReader]::new([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)
$payload = ConvertFrom-Json -InputObject $reader.ReadToEnd()
$reader.Dispose()

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$synthType = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$streamType = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$voices = @($synthType::AllVoices | Where-Object { $_.Language -eq 'zh-CN' })
$names = @{
    'default' = 'Microsoft Kangkang'
    'kangkang' = 'Microsoft Kangkang'
    'huihui' = 'Microsoft Huihui'
    'yaoyao' = 'Microsoft Yaoyao'
}
$voice = $voices | Where-Object { $_.DisplayName -eq $names[$payload.voice_id] } | Select-Object -First 1
if ($null -eq $voice -and $payload.voice_id -eq 'default' -and $voices.Count -gt 0) {
    $voice = $voices[0]
}
if ($null -eq $voice) { exit 2 }

$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$synth = $synthType::new()
try {
    $synth.Voice = $voice
    $operation = $synth.SynthesizeTextToStreamAsync($payload.text)
    $task = $asTask.MakeGenericMethod($streamType).Invoke($null, @($operation))
    $task.Wait()
    $wav = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($task.Result)
    try {
        $outputStream = [Console]::OpenStandardOutput()
        $wav.CopyTo($outputStream)
        $outputStream.Flush()
    } finally {
        $wav.Dispose()
    }
} finally {
    $synth.Dispose()
}
"""


def synthesize_wav(text: str, voice_id: str = "default") -> bytes:
    """Return a PCM WAV recording without playing it on the server."""
    if os.name != "nt":
        raise RuntimeError("当前语音合成服务需要 Windows 普通话音色")

    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    payload = json.dumps({"text": text, "voice_id": voice_id}, ensure_ascii=False).encode("utf-8")
    try:
        result = subprocess.run(
            [str(powershell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _SYNTHESIZE],
            input=payload,
            capture_output=True,
            timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("本地语音合成超时，请重试") from exc
    except OSError as exc:
        raise RuntimeError("无法启动 Windows 语音合成服务") from exc

    if result.returncode == 2:
        raise RuntimeError("Windows 中未找到所选的普通话音色")
    if result.returncode or result.stdout[:4] != b"RIFF" or result.stdout[8:12] != b"WAVE":
        raise RuntimeError("Windows 语音合成未能生成 WAV 录音")
    return result.stdout
