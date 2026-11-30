using System;
using System.Collections;
using System.Diagnostics;
using System.IO;
using UnityEngine;
using UnityEngine.Networking;
using Debug = UnityEngine.Debug;

namespace HexQuest
{
    /// <summary>
    /// Standalone game: starts the bundled game server (Server/hexquest-server.exe next to HexQuest.exe) when
    /// the game launches, and stops it when the game quits.
    ///
    /// It only acts when the server address in Settings points at this computer (localhost / 127.0.0.1) and
    /// nothing answers there yet: a server you started yourself (Python, the distributed cluster, Docker) is
    /// used as it is, and a remote address is never touched. The server is given this game's process id and
    /// exits by itself if the game crashes. Its output goes to Server/server.log.
    /// In the Unity editor there is no bundled server, so nothing is started (run the Python server as usual).
    /// </summary>
    public class LocalServerLauncher : MonoBehaviour
    {
        public bool Starting { get; private set; }
        public string Status { get; private set; } = "";

        Process proc;
        StreamWriter log;
        readonly object logLock = new object();

        public static string GameFolder { get { return Path.GetDirectoryName(Application.dataPath); } }
        public static string ServerExe { get { return Path.Combine(GameFolder, "Server", "hexquest-server.exe"); } }

        public void EnsureServer(string wsUrl)
        {
            if (Starting || (proc != null && !proc.HasExited)) return;
            StartCoroutine(Run(wsUrl));
        }

        IEnumerator Run(string wsUrl)
        {
            Uri uri;
            if (!Uri.TryCreate(wsUrl.Trim(), UriKind.Absolute, out uri)) yield break;
            if (!(uri.Host == "127.0.0.1" || uri.Host == "localhost")) yield break;   // remote server: not ours
            string health = "http://127.0.0.1:" + uri.Port + "/health";
            Starting = true;

            bool up = false;
            yield return Probe(health, 1, ok => up = ok);
            if (up) { Status = "Using the game server already running"; Starting = false; yield break; }
            if (!File.Exists(ServerExe)) { Starting = false; yield break; }            // editor / no bundle

            try
            {
                var info = new ProcessStartInfo
                {
                    FileName = ServerExe,
                    Arguments = "serve --host 127.0.0.1 --port " + uri.Port + " --parent-pid " + Process.GetCurrentProcess().Id,
                    WorkingDirectory = Path.GetDirectoryName(ServerExe),
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                };
                log = new StreamWriter(Path.Combine(Path.GetDirectoryName(ServerExe), "server.log"), false) { AutoFlush = true };
                proc = new Process { StartInfo = info, EnableRaisingEvents = true };
                proc.OutputDataReceived += (s, e) => Write(e.Data);
                proc.ErrorDataReceived += (s, e) => Write(e.Data);
                proc.Start();
                proc.BeginOutputReadLine();
                proc.BeginErrorReadLine();
                Status = "Starting the game server...";
            }
            catch (Exception e)
            {
                Status = "Could not start the game server: " + e.Message;
                Debug.LogWarning(Status);
                Starting = false;
                yield break;
            }

            float deadline = Time.realtimeSinceStartup + 30f;
            while (Time.realtimeSinceStartup < deadline && !proc.HasExited)
            {
                yield return Probe(health, 1, ok => up = ok);
                if (up) break;
                yield return new WaitForSecondsRealtime(0.3f);
            }
            Status = up ? "Game server started" : "The game server did not start (see Server/server.log)";
            Starting = false;
        }

        static IEnumerator Probe(string url, int timeout, Action<bool> done)
        {
            using (var req = UnityWebRequest.Get(url))
            {
                req.timeout = timeout;
                yield return req.SendWebRequest();
                done(req.result == UnityWebRequest.Result.Success);
            }
        }

        void Write(string line)
        {
            if (line == null) return;
            lock (logLock)
            {
                try { if (log != null) log.WriteLine(line); } catch (Exception) { }
            }
        }

        void OnApplicationQuit() { Stop(); }
        void OnDestroy() { Stop(); }

        void Stop()
        {
            try { if (proc != null && !proc.HasExited) proc.Kill(); } catch (Exception) { }
            proc = null;
            lock (logLock)
            {
                try { if (log != null) log.Dispose(); } catch (Exception) { }
                log = null;
            }
        }
    }
}
