// This file is subject to the terms and conditions defined
// in file 'LICENSE', which is part of this source code package.

// Modified by Workshop Batch Contributors on 2026-12-30 for isolated Workshop batch downloads.

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using SteamKit2;

namespace DepotDownloader;

internal static class WorkshopPaths
{
    internal static FileAttributes? Attributes(string path)
    {
        try { return File.GetAttributes(path); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
    }

    internal static void CheckRoot(string path, bool create = false)
    {
        var dir = new DirectoryInfo(path);
        if (dir.Parent == null || (OperatingSystem.IsWindows() && dir.FullName.StartsWith(@"\\")))
            throw new BatchError("invalid_output_root");
        var ancestors = new Stack<DirectoryInfo>();
        for (var parent = dir; parent != null; parent = parent.Parent) ancestors.Push(parent);
        foreach (var component in ancestors)
        {
            var flags = Attributes(component.FullName);
            if (flags == null && create)
            {
                component.Create();
                flags = Attributes(component.FullName);
            }
            if (flags == null || !flags.Value.HasFlag(FileAttributes.Directory) || flags.Value.HasFlag(FileAttributes.ReparsePoint))
                throw new BatchError("invalid_output_root");
        }
    }

    internal static Uri CheckWebUri(string url)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var uri) || uri.Scheme != Uri.UriSchemeHttps ||
            !uri.IsDefaultPort || uri.UserInfo.Length != 0 || uri.Fragment.Length != 0 ||
            !(uri.IdnHost.Equals("steamusercontent.com", StringComparison.OrdinalIgnoreCase) ||
              uri.IdnHost.EndsWith(".steamusercontent.com", StringComparison.OrdinalIgnoreCase) ||
              uri.IdnHost is "steamusercontent-a.akamaihd.net" or "steamuserimages-a.akamaihd.net") ||
            !uri.AbsolutePath.StartsWith("/ugc/", StringComparison.Ordinal))
            throw new BatchError("unsupported_web_source");
        return uri;
    }

    internal static string[] CheckRelativeFile(string path)
    {
        if (string.IsNullOrEmpty(path) || path.Length > 4096 || (!OperatingSystem.IsWindows() && path.Contains('\\')))
            throw new BatchError("unsafe_content_path");
        var parts = path.Split('/', '\\');
        if (parts[0].Equals(".DepotDownloader", StringComparison.OrdinalIgnoreCase))
            throw new BatchError("reserved_content_path");
        foreach (var p in parts)
        {
            // Reject 8.3 aliases and non-canonical spellings on case/normalization-insensitive filesystems.
            var tilde = p.LastIndexOf('~');
            if (p.Length is 0 or > 255 || !p.IsNormalized(NormalizationForm.FormC) ||
                (tilde >= 0 && tilde + 1 < p.Length && char.IsAsciiDigit(p[tilde + 1])) || p.EndsWith(' ') || p.EndsWith('.') ||
                p.Any(c => char.IsControl(c) || "<>:\"|?*".Contains(c)))
                throw new BatchError("unsafe_content_path");
            var stem = p.Split('.')[0].TrimEnd(' ').ToUpperInvariant();
            if (stem is "CON" or "PRN" or "AUX" or "NUL" or "CONIN$" or "CONOUT$" ||
                (stem.Length == 4 && (stem.StartsWith("COM", StringComparison.Ordinal) || stem.StartsWith("LPT", StringComparison.Ordinal)) &&
                 "0123456789¹²³".Contains(stem[3])))
                throw new BatchError("unsafe_content_path");
        }
        return parts;
    }

    internal static void CheckManifest(DepotManifest manifest, uint depotId, ulong manifestId)
    {
        if (manifest.DepotID != depotId || manifest.ManifestGID != manifestId || manifest.FilenamesEncrypted ||
            !manifest.Files.Any(f => !f.Flags.HasFlag(EDepotFileFlag.Directory)))
            throw new BatchError("invalid_manifest");
        var paths = new Dictionary<string, (string Spelling, bool Directory, bool Explicit)>(StringComparer.OrdinalIgnoreCase);
        foreach (var file in manifest.Files)
        {
            if (file.Flags.HasFlag(EDepotFileFlag.Symlink) || !string.IsNullOrEmpty(file.LinkTarget))
                throw new BatchError("unsupported_link");
            if (!file.Flags.HasFlag(EDepotFileFlag.Directory))
            {
                if (file.FileHash?.Length != 20 || file.TotalSize > long.MaxValue)
                    throw new BatchError("invalid_manifest");
                ulong next = 0;
                foreach (var chunk in file.Chunks.OrderBy(c => c.Offset))
                {
                    if (chunk.Offset != next || chunk.UncompressedLength is 0 or > int.MaxValue ||
                        chunk.UncompressedLength > file.TotalSize - next || chunk.ChunkID?.Length != 20)
                        throw new BatchError("invalid_chunk_layout");
                    next += chunk.UncompressedLength;
                }
                if (next != file.TotalSize) throw new BatchError("invalid_chunk_layout");
            }
            var parts = CheckRelativeFile(file.FileName);
            var prefix = "";
            for (var i = 0; i < parts.Length; i++)
            {
                prefix = i == 0 ? parts[i] : prefix + "/" + parts[i];
                var terminal = i == parts.Length - 1;
                var dir = !terminal || file.Flags.HasFlag(EDepotFileFlag.Directory);
                var wasExplicit = false;
                if (paths.TryGetValue(prefix, out var previous))
                {
                    if (!string.Equals(prefix, previous.Spelling, StringComparison.Ordinal) || previous.Directory != dir ||
                        (terminal && previous.Explicit))
                        throw new BatchError("conflicting_content_path");
                    wasExplicit = previous.Explicit;
                }
                paths[prefix] = (prefix, dir, terminal || wasExplicit);
            }
        }
    }
    // Steam's file hash is SHA-1. This verifies the downloaded bytes against the authorized manifest.
    internal static async Task VerifyPayload(DepotManifest manifest, string stage, CancellationToken token)
    {
        foreach (var f in manifest.Files.Where(f => !f.Flags.HasFlag(EDepotFileFlag.Directory)))
        {
            token.ThrowIfCancellationRequested();
            var path = Path.Combine(stage, Path.Combine(CheckRelativeFile(f.FileName)));
            var flags = Attributes(path);
            if (flags == null || (flags.Value & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0)
                throw new BatchError("content_integrity_failed");
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 81920,
                FileOptions.Asynchronous | FileOptions.SequentialScan);
            if ((ulong)stream.Length != f.TotalSize || !(await SHA1.HashDataAsync(stream, token)).AsSpan().SequenceEqual(f.FileHash))
                throw new BatchError("content_integrity_failed");
        }
    }

}
