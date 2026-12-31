import {
  createIcons, LayoutDashboard, Sparkles, Database, Columns3, BookOpen, History,
  ChartNoAxesCombined, Settings, ArrowUpRight, SquareTerminal, Menu, Layers, Play,
} from "lucide";

function renderIcons() {
  createIcons({ icons: {
    LayoutDashboard, Sparkles, Database, Columns3, BookOpen, History,
    ChartNoAxesCombined, Settings, ArrowUpRight, SquareTerminal, Menu, Layers, Play,
  }, attrs: { "aria-hidden": "true", "stroke-width": 1.7 } });
}
renderIcons();
document.addEventListener("htmx:afterSwap", renderIcons);
