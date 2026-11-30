using System.IO;
using System.Linq;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

namespace HexQuest
{
    /// <summary>
    /// Builds the standalone Windows game into Build/HexQuest/ and puts the bundled game server next to it
    /// (Build/HexQuest/Server/hexquest-server.exe, made by tools/build_app.py from backend/dist/).
    /// Menu: HexQuest > Build Windows App. Batch mode: -executeMethod HexQuest.BuildStandalone.Build
    /// The usual way is the one command `python tools/build_app.py`, which does both steps.
    /// </summary>
    public static class BuildStandalone
    {
        static string Root { get { return Path.GetFullPath(Path.Combine(Application.dataPath, "..")); } }
        public static string OutputFolder { get { return Path.Combine(Root, "Build", "HexQuest"); } }
        static string ServerBundle { get { return Path.Combine(Root, "backend", "dist", "hexquest-server"); } }

        [MenuItem("HexQuest/Build Windows App")]
        public static void BuildFromMenu()
        {
            if (Build()) EditorUtility.RevealInFinder(Path.Combine(OutputFolder, "HexQuest.exe"));
        }

        const string IconPath = "Assets/Icon/hexquest_icon.png";     // drawn by tools/make_icon.py

        /// <summary>Use the hex icon for the .exe, the window and the taskbar.</summary>
        [MenuItem("HexQuest/Apply App Icon")]
        public static void ApplyIcon()
        {
            var importer = AssetImporter.GetAtPath(IconPath) as TextureImporter;
            if (importer == null) { Debug.LogWarning("HexQuest: no icon at " + IconPath); return; }
            if (!importer.alphaIsTransparency || importer.textureCompression != TextureImporterCompression.Uncompressed)
            {
                importer.alphaIsTransparency = true;
                importer.textureCompression = TextureImporterCompression.Uncompressed;
                importer.mipmapEnabled = false;
                importer.maxTextureSize = 1024;
                importer.SaveAndReimport();
            }
            var tex = AssetDatabase.LoadAssetAtPath<Texture2D>(IconPath);
            PlayerSettings.SetIcons(NamedBuildTarget.Unknown, new[] { tex }, IconKind.Any);
            AssetDatabase.SaveAssets();
        }

        public static bool Build()
        {
            ApplyIcon();
            var scenes = EditorBuildSettings.scenes.Where(s => s.enabled).Select(s => s.path).ToArray();
            if (scenes.Length == 0) scenes = new[] { "Assets/Scenes/SampleScene.unity" };
            var keep = new[] { "data" };                    // never delete saved matches of a copied game folder
            if (Directory.Exists(OutputFolder))
                foreach (var entry in Directory.GetFileSystemEntries(OutputFolder))
                {
                    if (keep.Contains(Path.GetFileName(entry))) continue;
                    if (Directory.Exists(entry)) Directory.Delete(entry, true); else File.Delete(entry);
                }
            Directory.CreateDirectory(OutputFolder);

            var report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
            {
                scenes = scenes,
                locationPathName = Path.Combine(OutputFolder, "HexQuest.exe"),
                target = BuildTarget.StandaloneWindows64,
                options = BuildOptions.None,
            });
            if (report.summary.result != BuildResult.Succeeded)
            {
                Debug.LogError("HexQuest build failed: " + report.summary.result);
                if (Application.isBatchMode) EditorApplication.Exit(1);
                return false;
            }

            if (Directory.Exists(ServerBundle))
            {
                CopyFolder(ServerBundle, Path.Combine(OutputFolder, "Server"));
                Debug.Log("HexQuest build: game server bundled from " + ServerBundle);
            }
            else
                Debug.LogWarning("HexQuest build: no bundled server at " + ServerBundle +
                                 " - the game will only find a server you start yourself. Run tools/build_app.py.");
            Debug.Log("HexQuest build succeeded: " + Path.Combine(OutputFolder, "HexQuest.exe"));
            return true;
        }

        static void CopyFolder(string from, string to)
        {
            Directory.CreateDirectory(to);
            foreach (var dir in Directory.GetDirectories(from, "*", SearchOption.AllDirectories))
                Directory.CreateDirectory(dir.Replace(from, to));
            foreach (var file in Directory.GetFiles(from, "*", SearchOption.AllDirectories))
                File.Copy(file, file.Replace(from, to), true);
        }
    }
}
